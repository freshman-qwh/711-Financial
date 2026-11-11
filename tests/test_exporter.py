import hashlib
import zipfile
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

import pytest
from pypdf import PdfReader, PdfWriter

from reimbursement import exporter
from reimbursement.models import Attachment, Batch, Expense, Snapshot, Trip


SPREADSHEET_NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def make_pdf(path: Path, widths: tuple[int, ...], *, encrypt: bool = False) -> None:
    with PdfWriter() as writer:
        for width in widths:
            writer.add_blank_page(width=width, height=300)
        if encrypt:
            writer.encrypt("test-password")
        writer.write(path)


def attachment(path: Path, id_: int, expense_id: int, kind: str, **changes) -> Attachment:
    item = Attachment(
        id_, 1, "差旅", expense_id, path.name, hashlib.sha256(path.read_bytes()).hexdigest(),
        path, kind, None, "", None,
    )
    return replace(item, **changes)


@pytest.fixture
def taxi_batch(tmp_path):
    source = tmp_path / "凭证源"
    source.mkdir()
    invoice = source / "电子票-000001.pdf"
    itinerary = source / "行程.pdf"
    make_pdf(invoice, (200,))
    make_pdf(itinerary, (400, 500))
    expense = Expense(1, 1, "差旅", "打车", "2026-11-06", 24758, "included", 1, "打车", "")
    return Snapshot(
        Batch(1, "测试人", "测试课题组", "2026-11-10"),
        (Trip(1, 1, "深圳出差", "2026-11-06", "2026-11-08"),),
        (expense,),
        (
            attachment(itinerary, 1, 1, "行程单", amount_cents=24758),
            attachment(invoice, 2, 1, "发票", amount_cents=24758, invoice_number="000001"),
        ),
    )


def workbook_values(path: Path, sheet_number: int, address: str) -> tuple[str, str]:
    with zipfile.ZipFile(path) as archive:
        sheet = ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{sheet_number}.xml"))
        cell = sheet.find(f".//x:c[@r='{address}']", SPREADSHEET_NS)
        if cell is None:
            raise AssertionError(f"Missing cell {address}")
        formula = cell.findtext("x:f", "", SPREADSHEET_NS)
        value = cell.findtext("x:v", "", SPREADSHEET_NS)
        if cell.attrib.get("t") == "s":
            strings = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            value = "".join(strings[int(value)].itertext())
        return formula, value


def test_merge_writes_invoice_first_and_excel_points_to_the_merged_pdf(tmp_path, taxi_batch):
    plan = exporter.build_plan(taxi_batch, merge_taxi=True)
    destination = tmp_path / "导出"
    destination.mkdir()

    exported = exporter.export_plan(plan, destination)

    assert not plan.errors
    assert not plan.warnings
    assert exported.name == "20261110-测试人-总额-247.58"
    assert plan.total_cents == 24758
    assert plan.paths == (
        "报销汇总.xlsx",
        "差旅-总额-247.58/20261106-深圳出差-20261108-247.58/20261106-打车-发票及行程单-247.58.pdf",
    )
    reader = PdfReader(exported / plan.paths[1])
    assert [int(page.mediabox.width) for page in reader.pages] == [200, 400, 500]
    workbook = exported / "报销汇总.xlsx"
    assert workbook_values(workbook, 1, "B9") == ("ROUND(SUM(B6:B8),2)", "247.58")
    assert workbook_values(workbook, 2, "H2")[1] == "247.58"
    assert workbook_values(workbook, 3, "F2")[1] == plan.paths[1]
    for item in taxi_batch.attachments:
        assert hashlib.sha256(item.path.read_bytes()).hexdigest() == item.sha256


@pytest.mark.parametrize("invalid", ["encrypted", "damaged", "missing_pair", "too_many"])
def test_unmergeable_taxi_keeps_separate_files(tmp_path, taxi_batch, invalid):
    items = list(taxi_batch.attachments)
    if invalid == "missing_pair":
        items.pop()
    else:
        path = tmp_path / "待核.pdf"
        if invalid == "damaged":
            path.write_bytes(b"invalid pdf")
        else:
            make_pdf(path, (720,), encrypt=invalid == "encrypted")
        item = attachment(path, 3, 1, "发票")
        if invalid == "too_many":
            items.append(item)
        else:
            items[1] = item
    snapshot = replace(taxi_batch, attachments=tuple(items))

    plan = exporter.build_plan(snapshot, merge_taxi=True)
    exported = exporter.export_plan(plan, tmp_path)

    assert not plan.errors
    assert any("分开" in warning for warning in plan.warnings)
    assert plan.total_cents == 24758
    assert len(plan.files) == len(items)
    assert all((exported / path).is_file() for path in plan.paths)
    assert all((exported / row.relative_path).read_bytes() == row.attachments[0].path.read_bytes()
               for row in plan.files)


def test_duplicate_invoice_blocks_only_when_both_expenses_are_included(tmp_path, taxi_batch):
    second = replace(taxi_batch.expenses[0], id=2, title="同日另一笔")
    document = tmp_path / "重复开票.pdf"
    make_pdf(document, (600,))
    duplicate = attachment(document, 3, 2, "发票", invoice_number=" ０００００１ ")
    snapshot = replace(
        taxi_batch, expenses=(*taxi_batch.expenses, second),
        attachments=(*taxi_batch.attachments, duplicate),
    )
    blocked = exporter.build_plan(snapshot)
    issue = next(issue for issue in blocked.issues if "同一张发票" in issue.message)
    assert issue.blocking
    assert issue.target == ("attachment", duplicate.id)
    with pytest.raises(ValueError, match="预检"):
        exporter.export_plan(blocked, tmp_path)

    pending = exporter.build_plan(replace(snapshot, expenses=(
        taxi_batch.expenses[0], replace(second, status="pending"),
    )))
    assert pending.errors == (
        "「同日另一笔」仍待核对，请核对后点击「确认并计入」。补充文件请作为项目或行程的附件。",
    )

    archived = exporter.build_plan(replace(snapshot, expenses=(
        taxi_batch.expenses[0], replace(second, date="", status="archived"),
    )))
    assert not archived.errors
    assert archived.total_cents == 24758
    exported = exporter.export_plan(archived, tmp_path)
    workbook = exported / "报销汇总.xlsx"
    assert workbook_values(workbook, 2, "G3")[1] == "仅附材料"
    assert workbook_values(workbook, 2, "H3")[1] == "0.0"
    archived_file = next(item for item in archived.files if item.expense_id == second.id)
    assert (exported / archived_file.relative_path).read_bytes() == document.read_bytes()


def test_preflight_keeps_individual_targets_for_same_named_materials(taxi_batch):
    first, second = taxi_batch.attachments
    snapshot = replace(taxi_batch, attachments=(
        replace(first, expense_id=None),
        replace(second, expense_id=None, original_name=first.original_name),
    ))

    plan = exporter.build_plan(snapshot)

    message = f"「{first.original_name}」尚未归到报销项目或差旅行程。"
    assert plan.errors == (message,)
    assert [issue.target for issue in plan.issues if issue.message == message] == [
        ("attachment", first.id),
        ("attachment", second.id),
    ]
    assert any(not issue.blocking and issue.target == ("expense", taxi_batch.expenses[0].id)
               for issue in plan.issues)


def test_preflight_flags_existing_multi_invoice_underclaim_without_changing_claim(tmp_path, taxi_batch):
    original = taxi_batch.expenses[0]
    extra_file = tmp_path / "另一张发票.pdf"
    make_pdf(extra_file, (610,))
    extra = attachment(extra_file, 3, original.id, "发票", amount_cents=3100, invoice_number="000002")
    snapshot = replace(taxi_batch, attachments=(*taxi_batch.attachments, extra))

    plan = exporter.build_plan(snapshot)

    assert not plan.errors
    assert plan.total_cents == 24758
    assert len(plan.issues) == 1
    issue = plan.issues[0]
    assert issue.target == ("expense", original.id)
    assert not issue.blocking
    assert "¥247.58" in issue.message
    assert "¥278.58" in issue.message

    explicit_manual = replace(snapshot, expenses=(replace(original, amount_mode="manual"),))
    plan = exporter.build_plan(explicit_manual)

    assert not plan.issues
    assert plan.total_cents == 24758


def test_separate_same_day_same_amount_and_safe_filenames_zip(tmp_path, taxi_batch):
    first = replace(taxi_batch.expenses[0], title='CON:<打车> / ' + ("很长" * 40) + "000001")
    second = replace(first, id=2)
    document = tmp_path / "第二笔.pdf"
    make_pdf(document, (601,))
    independent = attachment(document, 3, 2, "发票", invoice_number="000002")
    snapshot = replace(taxi_batch, expenses=(first, second), attachments=(*taxi_batch.attachments, independent))

    plan = exporter.build_plan(snapshot)
    exported = exporter.export_plan(plan, tmp_path, as_zip=True)

    assert not plan.errors
    assert plan.total_cents == 49516
    assert len(plan.files) == 3
    assert len({item.relative_path for item in plan.files}) == 3
    assert any(item.relative_path.endswith("-02.pdf") for item in plan.files)
    assert all("000001" not in path and "<" not in path for path in plan.paths)
    with zipfile.ZipFile(exported) as archive:
        assert archive.testzip() is None
        names = {item.filename for item in archive.infolist() if not item.is_dir()}
        assert names == {f"{plan.root_name}/{path}" for path in plan.paths}


def test_protected_destination_and_existing_output_are_untouched(tmp_path, taxi_batch):
    plan = exporter.build_plan(taxi_batch)
    historical = tmp_path / "仅模拟历史目录"
    historical.mkdir()
    nested = historical / "下级目录"
    nested.mkdir()
    with pytest.raises(ValueError, match="历史材料"):
        exporter.export_plan(plan, nested, protected_roots=(historical,))
    assert list(nested.iterdir()) == []

    result = tmp_path / plan.root_name
    result.mkdir()
    marker = result / "已有材料.txt"
    marker.write_bytes(b"preserve existing")
    with pytest.raises(ValueError, match="已存在"):
        exporter.export_plan(plan, tmp_path)
    assert list(result.iterdir()) == [marker]
    assert marker.read_bytes() == b"preserve existing"


def test_write_failure_leaves_no_published_folder_and_can_retry(tmp_path, taxi_batch, monkeypatch):
    plan = exporter.build_plan(taxi_batch)
    original = exporter._write_workbook

    def fail(*args):
        raise OSError("simulated write failure")

    monkeypatch.setattr(exporter, "_write_workbook", fail)
    with pytest.raises(OSError, match="simulated write failure"):
        exporter.export_plan(plan, tmp_path)
    assert sorted(item.name for item in tmp_path.iterdir()) == ["凭证源"]

    monkeypatch.setattr(exporter, "_write_workbook", original)
    assert exporter.export_plan(plan, tmp_path).is_dir()


def test_changed_working_copy_is_detected_before_publishing(tmp_path, taxi_batch):
    plan = exporter.build_plan(taxi_batch)
    taxi_batch.attachments[0].path.write_bytes(b"tampered")

    with pytest.raises(ValueError, match="工作副本"):
        exporter.export_plan(plan, tmp_path)
    assert sorted(item.name for item in tmp_path.iterdir()) == ["凭证源"]

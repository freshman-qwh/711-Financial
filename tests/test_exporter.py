import hashlib
import zipfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

import pytest
from pypdf import PageObject, PdfReader, PdfWriter

from reimbursement import exporter
from reimbursement.models import Attachment, Batch, Expense, Snapshot, Trip


SPREADSHEET_NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
DOCUMENT_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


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


@pytest.mark.parametrize("evidence", ["expense_title", "recognition"])
def test_taxi_pair_can_be_inferred_without_manual_expense_kind(taxi_batch, evidence):
    expense = replace(taxi_batch.expenses[0], title="市内交通", kind="")
    itinerary, invoice = taxi_batch.attachments
    if evidence == "expense_title":
        expense = replace(expense, title="高德打车")
    else:
        itinerary = replace(itinerary, recognition={"evidence": {"kind": {"page": 1, "text": "滴滴行程单"}}})
    # The preview is available during review, while actual export still requires confirmation.
    snapshot = replace(taxi_batch, expenses=(replace(expense, status="pending"),), attachments=(itinerary, invoice))
    preview = exporter.preview_expense_files(snapshot, expense.id)
    assert len(preview.files) == 2
    assert preview.taxi_merge.page_counts == (1, 2)
    assert preview.merged_files[0].attachments == (invoice, itinerary)

    confirmed = replace(snapshot, expenses=(expense,))
    plan = exporter.build_plan(confirmed, merge_taxi=True)
    assert not plan.errors
    assert [Path(item.relative_path).name for item in plan.files] == [
        item.relative_path for item in preview.merged_files
    ]


def test_toll_invoice_with_itinerary_stays_separate_even_if_marked_taxi(taxi_batch):
    expense = replace(taxi_batch.expenses[0], title="高速通行费")
    itinerary, invoice = taxi_batch.attachments
    invoice = replace(invoice, recognition={"title": "过路费"})
    snapshot = replace(taxi_batch, expenses=(expense,), attachments=(itinerary, invoice))

    preview = exporter.preview_expense_files(snapshot, expense.id)
    plan = exporter.build_plan(snapshot, merge_taxi=True)

    assert not preview.taxi_merge.pair
    assert not preview.merged_files
    assert not plan.warnings
    assert len(plan.files) == 2
    assert [Path(item.relative_path).name for item in plan.files] == [item.relative_path for item in preview.files]


def test_plain_invoice_and_itinerary_do_not_imply_taxi(taxi_batch):
    expense = replace(taxi_batch.expenses[0], title="差旅费用", kind="")
    snapshot = replace(taxi_batch, expenses=(expense,))

    assert not exporter.preview_expense_files(snapshot, expense.id).taxi_merge.pair
    assert len(exporter.build_plan(snapshot, merge_taxi=True).files) == 2


@pytest.mark.parametrize("source", ["saved_recognition", "native_text"])
def test_legacy_blank_attachment_kinds_can_still_merge(taxi_batch, monkeypatch, source):
    expense = replace(taxi_batch.expenses[0], title="市内交通", kind="")
    itinerary, invoice = taxi_batch.attachments
    if source == "saved_recognition":
        itinerary = replace(itinerary, kind="", recognition={"kind": "行程单", "title": "滴滴出行"})
        invoice = replace(invoice, kind="", recognition={"kind": "发票"})
    else:
        texts = {200: "电子发票\n开票日期 2026年11月6日", 400: "高德打车行程单\n乘车日期 2026年11月6日"}
        monkeypatch.setattr(PageObject, "extract_text", lambda page: texts.get(int(page.mediabox.width), ""))
        itinerary, invoice = replace(itinerary, kind=""), replace(invoice, kind="")
    snapshot = replace(taxi_batch, expenses=(expense,), attachments=(itinerary, invoice))

    preview = exporter.preview_expense_files(snapshot, expense.id)
    assert preview.taxi_merge.pair == (invoice, itinerary)
    assert [item.label for item in preview.files] == ["行程单", "发票"]
    assert len(exporter.build_plan(snapshot, merge_taxi=True).files) == 1

    manually_classified = replace(snapshot, attachments=(itinerary, replace(invoice, kind="说明")))
    assert not exporter.preview_expense_files(manually_classified, expense.id).taxi_merge.pair


def test_existing_combined_pdf_is_labeled_and_copied_unchanged(tmp_path, taxi_batch):
    expense = taxi_batch.expenses[0]
    source = tmp_path / "合并票据.pdf"
    make_pdf(source, (300, 500))
    existing = attachment(source, 3, expense.id, "发票", recognition={"document_kinds": ["发票", "行程单"]})
    snapshot = replace(taxi_batch, attachments=(existing,))

    preview = exporter.preview_expense_files(snapshot, expense.id)
    assert preview.taxi_merge.existing == (existing,)
    assert not preview.merged_files
    assert preview.files[0].relative_path == "20261106-打车-发票及行程单-247.58.pdf"

    plan = exporter.build_plan(snapshot, merge_taxi=True)
    assert not plan.warnings
    exported = exporter.export_plan(plan, tmp_path)
    assert len(plan.files) == 1
    assert (exported / plan.files[0].relative_path).read_bytes() == source.read_bytes()


def test_legacy_pdf_without_combination_metadata_uses_document_text(tmp_path, taxi_batch, monkeypatch):
    expense = taxi_batch.expenses[0]
    source = tmp_path / "早期导入.pdf"
    make_pdf(source, (300, 500))
    texts = {300: "电子发票\n发票号码 12345678901234\n开票日期 2026年11月6日", 500: "滴滴出行行程单\n乘车日期 2026年11月6日"}
    monkeypatch.setattr(PageObject, "extract_text", lambda page: texts.get(int(page.mediabox.width), ""))
    existing = attachment(source, 3, expense.id, "发票", recognition={"kind": "发票"})
    snapshot = replace(taxi_batch, attachments=(*taxi_batch.attachments, existing))

    preview = exporter.preview_expense_files(snapshot, expense.id)
    plan = exporter.build_plan(snapshot, merge_taxi=True)

    assert preview.taxi_merge.existing == (existing,)
    assert not preview.merged_files
    assert len(plan.files) == 3
    assert all(len(item.attachments) == 1 for item in plan.files)
    assert not plan.warnings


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


def test_two_large_invoices_with_one_verification_reports_the_unmatched_invoice(taxi_batch):
    expense = replace(taxi_batch.expenses[0], amount_mode="manual")
    _, first = taxi_batch.attachments
    second = replace(first, id=3, invoice_number="000002", amount_cents=50300)
    verification = replace(first, id=4, kind="发票核验", invoice_number=" ０００ ００１ ")
    snapshot = replace(taxi_batch, expenses=(expense,), attachments=(first, second, verification))

    plan = exporter.build_plan(snapshot, receipt_threshold_cents=20000)

    assert not plan.errors
    assert plan.issues == (
        exporter.ExportIssue("「打车」缺少 1 张大额发票的核验材料（发票号 000002），请补充发票核验。",
                             False, ("expense", expense.id)),
    )
    both_verified = replace(snapshot, attachments=(
        *snapshot.attachments, replace(verification, id=5, invoice_number="000002"),
    ))
    assert not exporter.build_plan(both_verified, receipt_threshold_cents=20000).warnings


def test_numbered_verification_is_consumed_once_even_for_matching_copies(taxi_batch):
    expense = replace(taxi_batch.expenses[0], amount_mode="manual")
    _, first = taxi_batch.attachments
    copy = replace(first, id=3)
    verification = replace(first, id=4, kind="发票核验")
    snapshot = replace(taxi_batch, expenses=(expense,), attachments=(first, copy, verification))

    plan = exporter.build_plan(snapshot, receipt_threshold_cents=20000)

    assert len(plan.warnings) == 1
    assert "缺少 1 张" in plan.warnings[0]


def test_unidentified_verification_is_used_once_after_exact_matches(taxi_batch):
    expense = replace(taxi_batch.expenses[0], amount_mode="manual")
    _, base = taxi_batch.attachments
    first = replace(base, id=1, invoice_number="000001", amount_cents=21000)
    second = replace(base, id=2, invoice_number="000002", amount_cents=32000)
    third = replace(base, id=3, invoice_number="", amount_cents=43000)
    boundary = replace(base, id=4, invoice_number="000004", amount_cents=20000)
    supporting = replace(base, id=5, invoice_number="000005", amount_cents=51000, amount_role="supporting")
    unknown_amount = replace(base, id=6, invoice_number="000006", amount_cents=None)
    fallback = replace(base, id=7, kind="发票核验", invoice_number="　")
    exact = replace(base, id=8, kind="发票核验", invoice_number="０００００１")
    unrelated = replace(base, id=9, kind="发票核验", invoice_number="000010")
    snapshot = replace(
        taxi_batch, expenses=(expense,),
        attachments=(fallback, first, second, third, exact, unrelated, boundary, supporting, unknown_amount),
    )

    plan = exporter.build_plan(snapshot, receipt_threshold_cents=20000)

    assert plan.warnings == (
        "「打车」有 1 张大额发票使用无票号核验附件（发票号 000002），核验票号待核对。",
        "「打车」缺少 1 张大额发票的核验材料（¥430.00），请补充发票核验。",
    )
    assert not exporter.build_plan(snapshot).warnings

    archived = replace(snapshot, expenses=(replace(expense, status="archived"),))
    assert not exporter.build_plan(archived, receipt_threshold_cents=20000).warnings


@pytest.mark.parametrize("as_zip", [False, True])
def test_attachment_index_relative_hyperlinks_survive_moving_or_unpacking_export(tmp_path, taxi_batch, as_zip):
    expense = replace(taxi_batch.expenses[0], title="打车 中转# 100%20")
    trip = replace(taxi_batch.trips[0], name="深圳 会议 [会务]")
    snapshot = replace(taxi_batch, expenses=(expense,), trips=(trip,))
    plan = exporter.build_plan(snapshot, merge_taxi=as_zip)

    exported = exporter.export_plan(plan, tmp_path, as_zip=as_zip)
    moved_dir = tmp_path / "搬到 新目录"
    if as_zip:
        with zipfile.ZipFile(exported) as archive:
            archive.extractall(moved_dir)
        moved_dir /= plan.root_name
    else:
        exported.rename(moved_dir)
    workbook = moved_dir / exporter.WORKBOOK_NAME

    with zipfile.ZipFile(workbook) as archive:
        sheet = ElementTree.fromstring(archive.read("xl/worksheets/sheet3.xml"))
        rels = ElementTree.fromstring(archive.read("xl/worksheets/_rels/sheet3.xml.rels"))
    hyperlinks = sheet.findall("x:hyperlinks/x:hyperlink", SPREADSHEET_NS)
    relationships = {node.attrib["Id"]: node.attrib for node in rels.findall(f"{{{PACKAGE_REL_NS}}}Relationship")}
    assert len(hyperlinks) == len(plan.files)
    for row, (hyperlink, item) in enumerate(zip(hyperlinks, plan.files), start=2):
        reference = f"F{row}"
        assert hyperlink.attrib["ref"] == reference
        assert "location" not in hyperlink.attrib
        relationship = relationships[hyperlink.attrib[f"{{{DOCUMENT_REL_NS}}}id"]]
        assert relationship["Type"] == f"{DOCUMENT_REL_NS}/hyperlink"
        assert relationship["TargetMode"] == "External"
        target = relationship["Target"]
        assert target == quote(item.relative_path, safe="/")
        assert "%20" in target and "%23" in target and "%2520" in target
        parsed = urlsplit(target)
        assert not (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment)
        located = workbook.parent / unquote(parsed.path)
        assert located.read_bytes().startswith(b"%PDF-")
        assert workbook_values(workbook, 3, reference)[1] == item.relative_path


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
    assert any(item.relative_path.endswith("-02-发票-247.58.pdf") for item in plan.files if item.expense_id == 2)
    assert all("000001" not in path and "<" not in path for path in plan.paths)
    with zipfile.ZipFile(exported) as archive:
        assert archive.testzip() is None
        names = {item.filename for item in archive.infolist() if not item.is_dir()}
        assert names == {f"{plan.root_name}/{path}" for path in plan.paths}


def test_project_numbers_match_each_attachment_and_both_export_modes(tmp_path, taxi_batch):
    first = replace(taxi_batch.expenses[0], title="打<车")
    second = replace(first, id=2, title="打?车", amount_cents=8320)
    other_trip = replace(taxi_batch.trips[0], id=2, name="另一趟出差")
    third = replace(first, id=3, trip_id=other_trip.id)
    extra_items = []
    for item_id, expense_id, kind, cents in (
        (3, 2, "发票", 8320), (4, 2, "行程单", 8320), (5, 2, "支付记录", 8320),
        (6, 2, "支付记录", 5000), (7, 3, "发票", 24758),
    ):
        path = tmp_path / f"凭证{item_id}.pdf"
        make_pdf(path, (700 + item_id,))
        extra_items.append(attachment(path, item_id, expense_id, kind, amount_cents=cents))
    snapshot = replace(
        taxi_batch, expenses=(third, second, first), trips=(*taxi_batch.trips, other_trip),
        attachments=tuple(reversed((*taxi_batch.attachments, *extra_items))),
    )

    preview = exporter.preview_expense_files(snapshot, second.id)
    separate = exporter.build_plan(snapshot)
    merged = exporter.build_plan(snapshot, merge_taxi=True)

    assert {item.relative_path for item in preview.files} == {
        "20261106-打_车-02-发票-83.20.pdf",
        "20261106-打_车-02-行程单-83.20.pdf",
        "20261106-打_车-02-支付记录-83.20.pdf",
        "20261106-打_车-02-支付记录-50.00-02.pdf",
    }
    assert preview.merged_files[0].relative_path == "20261106-打_车-02-发票及行程单-83.20.pdf"
    for plan, preview_files in ((separate, preview.files), (merged, preview.merged_files)):
        assert [Path(item.relative_path).name for item in plan.files if item.expense_id == second.id] == [
            item.relative_path for item in preview_files
        ]
        assert all("20261106-打_车-02-" not in item.relative_path for item in plan.files if item.expense_id != second.id)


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

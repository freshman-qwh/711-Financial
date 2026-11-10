"""Run read-only acceptance cases against the three local history folders."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from contextlib import closing
from hashlib import file_digest, sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from reimbursement.exporter import ExportPlan, build_plan, export_plan
from reimbursement.models import Expense
from reimbursement.recognition import Recognition, recognize, render_preview
from reimbursement.store import Store


PEOPLE = ("李凯", "姬晨杰", "颜子博")
REFERENCE = "报销材料整理建议及参考模板"
REFERENCE_BATCH = "20230728-张三-总额-10112.01"


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _manifest(root: Path) -> dict[str, str | None]:
    """Keep relative paths and hashes in memory, including empty directories."""
    result = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root).as_posix()
        if path.is_file():
            result[relative] = _sha256(path)
        elif path.is_dir():
            result[relative + "/"] = None
    return result


def _find_one(root: Path, filename: str) -> Path:
    matches = list(root.rglob(filename))
    _check(len(matches) == 1, "历史样本路径缺失或有重复")
    return matches[0]


def _proof(
    store: Store,
    expense: Expense,
    source: Path,
    kind: str,
    cents: int,
    model_dir: Path | None = None,
) -> Recognition | None:
    attachment, created = store.import_file(expense.batch_id, expense.category, source, expense.id)
    _check(created, "不同凭证的导入结果意外重复")
    result = recognize(attachment.path, model_dir) if model_dir is not None else None
    store.update_attachment(
        attachment.id,
        kind=kind,
        amount_cents=cents,
        invoice_number=result["invoice_number"] if result and kind == "发票" else "",
        recognition=result,
    )
    return result


def _require_fields(result: Recognition | None, **expected: str | int) -> None:
    if result is None:
        raise AssertionError("未得到识别结果")
    actual = {key: result[key] for key in expected}
    if actual != expected:
        raise AssertionError(f"识别候选不符：期望 {expected}，得到 {actual}")


def _page_hashes(pdf: Path) -> list[str]:
    first_page, count = render_preview(pdf)
    pages = [sha256(first_page).hexdigest()]
    for index in range(1, count):
        png, reported_count = render_preview(pdf, index)
        _check(reported_count == count, "PDF 预览的页数不稳定")
        pages.append(sha256(png).hexdigest())
    return pages


def _check_export(plan: ExportPlan, output: Path) -> None:
    _check(output.name == plan.root_name, "导出批次名称与预检不一致")
    actual = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
    _check(actual == set(plan.paths), "导出文件清单与预检不一致")


def _taxi_replay(store: Store, root: Path, destination: Path, protected: tuple[Path, ...]) -> dict[str, int]:
    sample = root / PEOPLE[0] / "20260527-李凯-总额-167.49"
    fares = (
        (
            "2026-01-23", 2724,
            "20260123-【鞍马出行-27.24元-1个行程】高德打车电子发票.pdf",
            "20260123-【鞍马出行-27.24元-1个行程】高德打车电子行程单.pdf",
        ),
        (
            "2026-01-23", 2905,
            "20260123-【曹操出行-29.05元-1个行程】高德打车电子发票.pdf",
            "20260123-【曹操出行-29.05元-1个行程】高德打车电子行程单.pdf",
        ),
        (
            "2026-04-22", 5580, "20260422-【滴滴-55.8元】滴滴电子发票.pdf", "20260422-滴滴出行行程报销单.pdf",
        ),
        (
            "2026-05-18", 5540, "20260518-【滴滴-55.4元】滴滴电子发票.pdf", "20260518-滴滴出行行程报销单.pdf",
        ),
    )
    batch = store.create_batch("样本甲", "离线验收", "2026-05-27")
    trips = {
        day: store.create_trip(batch.id, "样本行程", day, day)
        for day in sorted({fare[0] for fare in fares})
    }
    for day, cents, invoice, itinerary in fares:
        expense = store.create_expense(
            batch.id, "差旅", title="打车", date=day, amount_cents=cents,
            kind="打车", trip_id=trips[day].id,
        )
        _proof(store, expense, _find_one(sample, invoice), "发票", cents)
        _proof(store, expense, _find_one(sample, itinerary), "行程单", cents)
        store.update_expense(expense.id, status="included")

    duplicate_source = _find_one(sample, fares[0][2])
    _, created = store.import_file(batch.id, "差旅", duplicate_source)
    _check(not created, "重复导入增加了打车凭证")
    snapshot = store.snapshot(batch.id)
    _check(len(snapshot.attachments) == 8 and len(snapshot.expenses) == 4, "打车样本应有八份凭证、四笔费用")
    separate = build_plan(snapshot)
    _check(not separate.errors and len(separate.files) == 8, "默认应按八份原凭证分开导出")
    merged = build_plan(snapshot, merge_taxi=True)
    _check(not merged.errors and len(merged.files) == 4, "开启合并后应生成四份打车 PDF")
    _check(merged.total_cents == separate.total_cents == 16749, "打车样本合计应为 167.49 元")
    output = export_plan(merged, destination, protected_roots=protected)
    _check_export(merged, output)
    pages = 0
    for item in merged.files:
        _check(tuple(part.kind for part in item.attachments) == ("发票", "行程单"), "合并顺序应为发票、行程单")
        expected = [digest for part in item.attachments for digest in _page_hashes(part.path)]
        actual = _page_hashes(output / item.relative_path)
        _check(actual == expected, "合并 PDF 的可见页面或顺序发生变化")
        pages += len(actual)
    return {"expenses": 4, "proofs": 8, "merged_pdfs": 4, "verified_pages": pages, "total_cents": 16749}


def _trip_replay(
    store: Store, root: Path, destination: Path, protected: tuple[Path, ...], model_dir: Path,
) -> dict[str, int | str]:
    reference = root / REFERENCE / REFERENCE_BATCH
    hashes = {value for value in _manifest(reference).values() if value is not None}
    _check(bool(hashes), "缺少用于排除模板残留的参考批次")
    sample = root / PEOPLE[1] / "20261021-姬晨杰-总额-332.6"
    history = _manifest(sample)
    copied = {name for name, digest in history.items() if digest in hashes}
    new_pdfs = {
        Path(name).name: sample / name
        for name in history.keys() - copied
        if Path(name).suffix.lower() == ".pdf"
    }
    _check(len(copied) == 8 and len(new_pdfs) == 6, "差旅样本应排除八个模板文件并保留六份 PDF")
    batch = store.create_batch("样本乙", "离线验收", "2026-10-21")
    trip = store.create_trip(batch.id, "样本行程", "2026-10-21", "2026-10-21")
    fares = (
        ("打车", 22560, "20261021-滴滴电子发票-225.60.pdf", "20261021-滴滴出行行程报销单-225.60.pdf"),
        ("过路费", 5300, "20261021-过路费-53.pdf", "20261021-过路费行程单-53.pdf"),
        ("过路费", 5400, "20261021-过路费-54.pdf", "20261021-过路费行程单-54.pdf"),
    )
    _check(set(new_pdfs) == {file for row in fares for file in row[2:]}, "六份当期凭证的归组清单发生变化")
    for title, cents, invoice, itinerary in fares:
        taxi = title == "打车"
        expense = store.create_expense(
            batch.id, "差旅", title=title, date="2026-10-21", amount_cents=cents,
            kind="打车" if taxi else "交通", trip_id=trip.id,
        )
        use_model = model_dir if taxi else None
        invoice_result = _proof(store, expense, new_pdfs[invoice], "发票", cents, use_model)
        itinerary_result = _proof(store, expense, new_pdfs[itinerary], "行程单", cents, use_model)
        if taxi:
            _require_fields(invoice_result, kind="发票", invoice_date="2026-10-25", total_cents=22560)
            _require_fields(itinerary_result, kind="行程单", expense_date="2026-10-21", total_cents=22560)
        store.update_expense(expense.id, status="included")

    plan = build_plan(store.snapshot(batch.id))
    _check(not plan.errors and plan.total_cents == 33260 and len(plan.files) == 6, "差旅样本应为六份凭证、332.60 元")
    output = export_plan(plan, destination, protected_roots=protected)
    _check_export(plan, output)
    return {
        "expenses": 3, "proofs": 6, "template_files_excluded": 8, "total_cents": 33260,
        "travel_date": "2026-10-21", "invoice_date": "2026-10-25",
    }


def _tax_replay(
    store: Store, root: Path, destination: Path, protected: tuple[Path, ...], model_dir: Path,
) -> dict[str, int]:
    sample = root / PEOPLE[2] / "20260919-颜子博-总额-3075.3"
    source = _find_one(sample, "20260919-PPX控制器灯具-2760.pdf")
    batch = store.create_batch("样本丙", "离线验收", "2026-09-19")
    expense = store.create_expense(
        batch.id, "日常", title="灯具", date="2026-09-19", amount_cents=276000, kind="采购",
    )
    result = _proof(store, expense, source, "发票", 276000, model_dir)
    _require_fields(result, kind="发票", subtotal_cents=244248, tax_cents=31752, total_cents=276000)
    store.update_expense(expense.id, status="included")
    plan = build_plan(store.snapshot(batch.id))
    _check(not plan.errors and plan.total_cents == 276000 and len(plan.files) == 1, "灯具费用应计入 2760.00 元")
    output = export_plan(plan, destination, protected_roots=protected)
    _check_export(plan, output)
    return {"subtotal_cents": 244248, "tax_cents": 31752, "total_cents": 276000}


def _snapshot(roots: Iterable[Path]) -> dict[Path, dict[str, str | None]]:
    return {root: _manifest(root) for root in roots}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history-root", type=Path, required=True, help="包含三位成员目录及参考模板的资料根目录")
    parser.add_argument("--model-dir", type=Path, default=Path(__file__).resolve().parents[1] / "models")
    options = parser.parse_args()
    root = options.history_root.resolve()
    protected = tuple(root / name for name in (*PEOPLE, REFERENCE))
    _check(all(path.is_dir() for path in protected), "缺少历史目录或参考模板")
    before = _snapshot(protected)
    _check(all(before[path] for path in protected), "历史目录或参考模板为空")
    try:
        with TemporaryDirectory(prefix="reimbursement-history-") as directory:
            scratch = Path(directory).resolve()
            _check(not scratch.is_relative_to(root), "请使用资料根目录之外的系统临时目录")
            destination = scratch / "exports"
            destination.mkdir()
            with closing(Store(scratch / "ledger")) as store:
                summary = {
                    "taxi": _taxi_replay(store, root, destination, protected),
                    "trip": _trip_replay(store, root, destination, protected, options.model_dir),
                    "invoice_tax": _tax_replay(store, root, destination, protected, options.model_dir),
                }
    finally:
        _check(_snapshot(protected) == before, "历史目录清单或 SHA-256 发生变化")
        files = sum(digest is not None for path in protected[:3] for digest in before[path].values())
        print(f"只读校验通过：三位成员共 {files} 个文件，相对清单和 SHA-256 完全一致。")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

import hashlib
import os
import re
import shutil
import tempfile
import unicodedata
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import xlsxwriter
from pypdf import PdfReader, PdfWriter

from .models import CATEGORIES, STATUS_LABELS, Attachment, Expense, Snapshot, money, voucher_total_cents


WORKBOOK_NAME = "报销汇总.xlsx"
ALLOWED_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png"}
INVALID_NAME_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_DEVICE_NAME = re.compile(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)")


@dataclass(frozen=True, slots=True)
class ExportFile:
    relative_path: str
    attachments: tuple[Attachment, ...]
    expense_id: int | None
    category: str
    trip_id: int | None
    label: str
    amount_cents: int | None


@dataclass(frozen=True, slots=True)
class ExportIssue:
    message: str
    blocking: bool
    target: tuple[str, int] | None = None


@dataclass(frozen=True, slots=True)
class ExportPlan:
    root_name: str
    total_cents: int
    issues: tuple[ExportIssue, ...]
    snapshot: Snapshot
    files: tuple[ExportFile, ...]
    folders: tuple[str, ...]
    category_totals: tuple[tuple[str, int], ...]
    trip_totals: tuple[tuple[int, str, int], ...]

    @property
    def errors(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(issue.message for issue in self.issues if issue.blocking))

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(issue.message for issue in self.issues if not issue.blocking))

    @property
    def paths(self) -> tuple[str, ...]:
        return (WORKBOOK_NAME, *(item.relative_path for item in self.files))


def _clean_name(text: str, fallback: str, limit: int) -> str:
    normalized = unicodedata.normalize("NFC", text)
    cleaned = INVALID_NAME_CHARACTERS.sub("_", normalized).strip(" .")
    cleaned = cleaned[:limit].rstrip(" .") or fallback
    if WINDOWS_DEVICE_NAME.match(cleaned):
        return f"_{cleaned}"
    return cleaned


def _unique_path(path: str, used: set[str]) -> str:
    parent, _, name = path.rpartition("/")
    stem, suffix = os.path.splitext(name)
    candidate = path
    counter = 1
    while candidate.casefold() in used:
        counter += 1
        unique_name = f"{stem}-{counter:02d}{suffix}"
        candidate = f"{parent}/{unique_name}" if parent else unique_name
    used.add(candidate.casefold())
    return candidate


def _invoice_key(number: str) -> str:
    return "".join(unicodedata.normalize("NFKC", number).split()).casefold()


def _date_is_valid(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _date_in_filename(value: str) -> str:
    return value.replace("-", "") if _date_is_valid(value) else "日期待核"


def _source_suffix(attachment: Attachment) -> str:
    return Path(attachment.original_name).suffix.lower()


def _pdf_page_count(path: Path) -> int:
    with path.open("rb") as source:
        reader = PdfReader(source)
        if reader.is_encrypted:
            raise ValueError("PDF 已加密")
        pages = len(reader.pages)
        if pages == 0:
            raise ValueError("PDF 没有页面")
        return pages


def _taxi_pair(
    expense: Expense, attachments: list[Attachment], issues: list[ExportIssue]
) -> tuple[Attachment, ...]:
    if expense.kind != "打车" or expense.status != "included":
        return ()
    target = ("expense", expense.id)
    invoices = [item for item in attachments if item.kind == "发票"]
    itineraries = [item for item in attachments if item.kind == "行程单"]
    if len(invoices) != 1 or len(itineraries) != 1:
        issues.append(ExportIssue(f"「{expense.title}」需要各一份发票和行程单，现按分开方式导出。", False, target))
        return ()
    pair = (invoices[0], itineraries[0])
    if any(_source_suffix(item) != ".pdf" for item in pair):
        issues.append(ExportIssue(f"「{expense.title}」的发票或行程单为图片，现按分开方式导出。", False, target))
        return ()
    try:
        for item in pair:
            _pdf_page_count(item.path)
    except Exception:
        issues.append(ExportIssue(f"「{expense.title}」有加密或无法读取的 PDF，现按分开方式导出。", False, target))
        return ()
    return pair


def build_plan(
    snapshot: Snapshot,
    *,
    merge_taxi: bool = False,
    receipt_threshold_cents: int | None = None,
) -> ExportPlan:
    batch = snapshot.batch
    issues: list[ExportIssue] = []

    def block(message, target=None):
        issues.append(ExportIssue(message, True, target))

    def warn(message, target):
        issues.append(ExportIssue(message, False, target))

    if not batch.person.strip() or not batch.unit.strip() or not _date_is_valid(batch.date):
        block("请填写报销人、单位和有效的提交日期。", ("batch", batch.id))
    if not snapshot.expenses and not snapshot.attachments:
        block("当前批次还没有报销项目或附件。")

    trips = {trip.id: trip for trip in snapshot.trips}
    expenses = {expense.id: expense for expense in snapshot.expenses}
    category_amounts: Counter[str] = Counter()
    trip_amounts: Counter[int] = Counter()
    used_trip_ids: set[int] = set()
    for expense in snapshot.expenses:
        target = ("expense", expense.id)
        title = expense.title or "未命名项目"
        if expense.category not in CATEGORIES or expense.status not in STATUS_LABELS:
            block(f"「{title}」的分类或计入状态无效。", target)
            continue
        if not expense.title.strip():
            block("请填写项目名称。", target)
        if expense.status == "pending":
            block(f"「{title}」仍待核对，请核对后点击「确认并计入」。补充文件请作为项目或行程的附件。", target)
        if expense.status == "included":
            if not _date_is_valid(expense.date) or expense.amount_cents is None:
                block(f"「{title}」缺少有效的发生日期或申报金额。", target)
            if expense.amount_cents is not None:
                category_amounts[expense.category] += expense.amount_cents
        if expense.category == "差旅":
            if expense.trip_id not in trips:
                block(f"「{title}」尚未分配差旅行程。", target)
                continue
            trip = trips[expense.trip_id]
            used_trip_ids.add(trip.id)
            if expense.status == "included" and expense.amount_cents is not None:
                trip_amounts[trip.id] += expense.amount_cents
            if _date_is_valid(expense.date) and not trip.start_date <= expense.date <= trip.end_date:
                warn(f"「{title}」的发生日期 {expense.date} 超出行程「{trip.name}」（{trip.start_date} 至 {trip.end_date}），可编辑行程日期或核对项目日期。", target)

    attached: dict[int, list[Attachment]] = defaultdict(list)
    trip_materials: list[Attachment] = []
    invoice_expenses: dict[str, int] = {}
    for item in snapshot.attachments:
        target = ("attachment", item.id)
        if not item.path.is_file():
            block(f"找不到「{item.original_name}」的工作副本，请重新导入。", target)
        if _source_suffix(item) not in ALLOWED_SUFFIXES:
            block(f"「{item.original_name}」的文件格式不受支持。", target)
        expense = expenses.get(item.expense_id)
        if expense is None:
            if item.expense_id is None and item.trip_id in trips and item.category == "差旅":
                trip_materials.append(item)
                used_trip_ids.add(item.trip_id)
            else:
                block(f"「{item.original_name}」尚未归到报销项目或差旅行程。", target)
            continue
        attached[expense.id].append(item)
        if item.kind == "发票" and item.amount_role != "supporting" and expense.status == "included":
            key = _invoice_key(item.invoice_number)
            if key:
                first = invoice_expenses.setdefault(key, expense.id)
                if first != expense.id:
                    block(
                        f"「{expenses[first].title}」和「{expense.title}」引用同一张发票，请核对计入金额。",
                        target,
                    )

    category_totals = tuple((key, category_amounts[key]) for key in CATEGORIES)
    total = sum(cents for _, cents in category_totals)
    root_name = f"{_date_in_filename(batch.date)}-{_clean_name(batch.person, '报销人', 32)}-总额-{money(total)}"
    category_folders = {
        category: f"{category}-总额-{money(amount)}" for category, amount in category_totals
    }
    trip_folder_counts: Counter[str] = Counter()
    trip_folders: dict[int, str] = {}
    trip_totals: list[tuple[int, str, int]] = []
    for trip in sorted(snapshot.trips, key=lambda row: (row.start_date, row.id)):
        if trip.id not in used_trip_ids:
            continue
        if (
            not trip.name.strip()
            or not _date_is_valid(trip.start_date)
            or not _date_is_valid(trip.end_date)
            or trip.start_date > trip.end_date
        ):
            block(f"行程「{trip.name}」的名称或起止日期无效。", ("trip", trip.id))
        name = _clean_name(trip.name, "行程", 36)
        start = _date_in_filename(trip.start_date)
        end = _date_in_filename(trip.end_date)
        amount = trip_amounts[trip.id]
        base = f"{start}-{name}-{end}-{money(amount)}"
        folder = base
        while folder.casefold() in trip_folder_counts:
            trip_folder_counts[base.casefold()] += 1
            index = trip_folder_counts[base.casefold()]
            folder = f"{start}-{name}-{index:02d}-{end}-{money(amount)}"
        trip_folder_counts[folder.casefold()] = 1
        trip_folders[trip.id] = folder
        trip_totals.append((trip.id, folder, amount))

    used_paths = {WORKBOOK_NAME.casefold()}
    files: list[ExportFile] = []
    for expense in sorted(snapshot.expenses, key=lambda row: (row.date, row.id)):
        if expense.category not in category_folders:
            continue
        target = ("expense", expense.id)
        group = sorted(attached[expense.id], key=lambda row: row.id)
        if not group and expense.status == "included":
            warn(f"「{expense.title}」还没有附件，请核对是否需要补件。", target)
        if expense.status == "included" and expense.amount_mode == "legacy" and expense.amount_cents is not None:
            voucher_total = voucher_total_cents(group, min_items=2)
            if voucher_total is not None and voucher_total != expense.amount_cents:
                warn(
                    f"「{expense.title}」的申报金额 ¥{money(expense.amount_cents)} 与附件合计 "
                    f"¥{money(voucher_total)} 不一致，请定位后核对。",
                    target,
                )
        if receipt_threshold_cents is not None and not any(
            item.kind == "发票核验" for item in group
        ):
            has_large_invoice = any(
                item.kind == "发票"
                and (item.amount_cents if item.amount_cents is not None else expense.amount_cents or 0)
                > receipt_threshold_cents
                for item in group
            )
            if has_large_invoice and expense.status == "included":
                warn(f"「{expense.title}」的发票金额超过提示门槛，请核对是否需要补充发票核验。", target)
        folder = category_folders[expense.category]
        if expense.category == "差旅" and expense.trip_id in trip_folders:
            folder += f"/{trip_folders[expense.trip_id]}"
        title = expense.title
        for item in group:
            number = item.invoice_number.strip()
            if number:
                title = title.replace(number, "")
        prefix = f"{folder}/{_date_in_filename(expense.date)}-{_clean_name(title, '费用', 38)}"
        pair = _taxi_pair(expense, group, issues) if merge_taxi else ()
        if pair:
            label = "发票及行程单"
            name = _unique_path(f"{prefix}-{label}-{money(expense.amount_cents)}.pdf", used_paths)
            files.append(
                ExportFile(name, pair, expense.id, expense.category, expense.trip_id, label, expense.amount_cents)
            )
        paired_ids = {item.id for item in pair}
        for item in group:
            if item.id in paired_ids:
                continue
            label = _clean_name(item.kind, "其他", 12)
            amount = item.amount_cents if item.amount_cents is not None else expense.amount_cents
            amount_part = f"-{money(amount) or '金额待核'}" if label != "说明" else ""
            name = _unique_path(f"{prefix}-{label}{amount_part}{_source_suffix(item)}", used_paths)
            files.append(ExportFile(name, (item,), expense.id, expense.category, expense.trip_id, label, amount))

    for item in sorted(trip_materials, key=lambda row: row.id):
        trip = trips[item.trip_id]
        folder = f"{category_folders['差旅']}/{trip_folders[trip.id]}"
        label = _clean_name(item.kind, "说明", 12)
        name = _unique_path(
            f"{folder}/{_date_in_filename(trip.start_date)}-{label}{_source_suffix(item)}", used_paths
        )
        files.append(ExportFile(name, (item,), None, "差旅", trip.id, label, item.amount_cents))

    used_categories = {expense.category for expense in snapshot.expenses}
    if trip_materials:
        used_categories.add("差旅")
    folders = [category_folders[category] for category in CATEGORIES if category in used_categories]
    folders.extend(f"{category_folders['差旅']}/{folder}" for folder in trip_folders.values())
    return ExportPlan(
        root_name,
        total,
        tuple(dict.fromkeys(issues)),
        snapshot,
        tuple(files),
        tuple(folders),
        category_totals,
        tuple(trip_totals),
    )


def _write_workbook(plan: ExportPlan, path: Path) -> None:
    snapshot = plan.snapshot
    trip_names = {trip_id: name for trip_id, name, _ in plan.trip_totals}
    options = {"strings_to_formulas": False, "strings_to_urls": False}
    with xlsxwriter.Workbook(path, options) as workbook:
        summary = workbook.add_worksheet("汇总")
        details = workbook.add_worksheet("费用明细")
        files = workbook.add_worksheet("附件索引")
        header = workbook.add_format({"bold": True, "bg_color": "#E7EFF7", "font_color": "#183450"})
        amount = workbook.add_format({"num_format": "0.00"})
        detail_headers = ["编号", "费用日期", "事项", "分类", "行程", "申报金额", "状态", "计入金额", "备注"]
        details.write_row(0, 0, detail_headers, header)
        details.set_column("A:B", 13)
        details.set_column("C:C", 30)
        details.set_column("D:D", 10)
        details.set_column("E:E", 43)
        details.set_column("F:H", 13)
        details.set_column("I:I", 45)
        details.set_column("J:J", None, None, {"hidden": True})
        details.write_string(0, 9, "行程编号", header)
        details.freeze_panes(1, 0)
        if snapshot.expenses:
            details.autofilter(0, 0, len(snapshot.expenses), len(detail_headers) - 1)
        for row, expense in enumerate(snapshot.expenses, start=1):
            details.write_row(
                row, 0, [expense.id, expense.date, expense.title, expense.category, trip_names.get(expense.trip_id, "")]
            )
            if expense.amount_cents is not None:
                details.write_number(row, 5, expense.amount_cents / 100, amount)
            details.write_string(row, 6, STATUS_LABELS[expense.status])
            included_amount = (expense.amount_cents or 0) if expense.status == "included" else 0
            excel_row = row + 1
            details.write_formula(
                row, 7, f'=IF(G{excel_row}="已计入",F{excel_row},0)', amount, included_amount / 100
            )
            details.write_string(row, 8, expense.notes)
            if expense.trip_id in trip_names:
                details.write_number(row, 9, expense.trip_id)

        summary.set_column("A:A", 52)
        summary.set_column("B:B", 28)
        for row, entry in enumerate(
            [("报销人", snapshot.batch.person), ("单位", snapshot.batch.unit), ("提交日期", snapshot.batch.date)]
        ):
            summary.write_row(row, 0, entry)
        summary.write_row(4, 0, ["分类", "计入金额"], header)
        end = max(2, len(snapshot.expenses) + 1)
        for row, (category, cents) in enumerate(plan.category_totals, start=5):
            summary.write_string(row, 0, category)
            formula = f"=ROUND(SUMIF('费用明细'!D2:D{end},A{row + 1},'费用明细'!H2:H{end}),2)"
            summary.write_formula(row, 1, formula, amount, cents / 100)
        summary.write_string(8, 0, "本批合计", header)
        summary.write_formula(8, 1, "=ROUND(SUM(B6:B8),2)", amount, plan.total_cents / 100)
        if plan.trip_totals:
            summary.write_row(10, 0, ["行程", "计入金额"], header)
            for row, (trip_id, name, cents) in enumerate(plan.trip_totals, start=11):
                summary.write_string(row, 0, name)
                formula = f"=ROUND(SUMIF('费用明细'!J2:J{end},{trip_id},'费用明细'!H2:H{end}),2)"
                summary.write_formula(row, 1, formula, amount, cents / 100)

        files.write_row(0, 0, ["费用编号", "分类", "行程", "凭证类型", "凭证金额", "导出相对路径", "金额说明"], header)
        files.set_column("A:B", 13)
        files.set_column("C:C", 43)
        files.set_column("D:E", 17)
        files.set_column("F:F", 92)
        files.set_column("G:G", 35)
        files.freeze_panes(1, 0)
        for row, item in enumerate(plan.files, start=1):
            files.write_row(row, 0, [item.expense_id, item.category, trip_names.get(item.trip_id, ""), item.label])
            if item.amount_cents is not None:
                files.write_number(row, 4, item.amount_cents / 100, amount)
            files.write_string(row, 5, item.relative_path)
            supplemental = item.expense_id is None or all(a.amount_role == "supporting" for a in item.attachments)
            files.write_string(row, 6, "补充材料，不计金额" if supplemental else "金额以费用明细的计入金额为准")


def _verify_content(path: Path, attachment: Attachment) -> None:
    with path.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != attachment.sha256:
        raise ValueError(f"「{attachment.original_name}」的工作副本与导入记录不一致，请重新导入。")


def _write_file(item: ExportFile, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if len(item.attachments) == 1:
        attachment = item.attachments[0]
        shutil.copyfile(attachment.path, target)
        _verify_content(target, attachment)
        return

    writer = PdfWriter()
    expected_pages = 0
    try:
        for attachment in item.attachments:
            with attachment.path.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
                if digest != attachment.sha256:
                    raise ValueError("源凭证内容有变化")
                source.seek(0)
                reader = PdfReader(source)
                if reader.is_encrypted or not reader.pages:
                    raise ValueError("PDF 已加密或没有页面")
                expected_pages += len(reader.pages)
                writer.append(reader, import_outline=False)
        writer.write(target)
        if _pdf_page_count(target) != expected_pages:
            raise ValueError("合并页数与原件页数不一致")
    except Exception as error:
        raise ValueError(f"合并「{target.name}」失败，请核对原件或切回分开导出。") from error
    finally:
        writer.close()


def export_plan(
    plan: ExportPlan,
    destination: Path,
    *,
    as_zip: bool = False,
    protected_roots: tuple[Path, ...] = (),
) -> Path:
    if plan.errors:
        raise ValueError("请先处理导出预检中的问题。")
    parent = destination.resolve()
    target = parent / (f"{plan.root_name}.zip" if as_zip else plan.root_name)
    target_resolved = target.resolve()
    for root in protected_roots:
        protected = root.resolve()
        if parent.is_relative_to(protected) or target_resolved.is_relative_to(protected):
            raise ValueError("请选择历史材料目录之外的导出位置。")
    if not parent.is_dir():
        raise ValueError("请选择一个已存在的导出文件夹。")
    if os.path.lexists(target):
        raise ValueError(f"导出位置已存在「{target.name}」，请选择其他位置。")

    with tempfile.TemporaryDirectory(prefix=".reimbursement-", dir=parent) as temporary:
        workspace = Path(temporary)
        folder = workspace / plan.root_name
        folder.mkdir()
        for directory in plan.folders:
            (folder / directory).mkdir(parents=True, exist_ok=True)
        for item in plan.files:
            _write_file(item, folder / item.relative_path)
        try:
            _write_workbook(plan, folder / WORKBOOK_NAME)
        except xlsxwriter.exceptions.XlsxWriterException as error:
            raise OSError("无法写入报销汇总表，请检查导出目录。") from error
        staged = folder
        if as_zip:
            staged = workspace / target.name
            with zipfile.ZipFile(staged, mode="x", compression=zipfile.ZIP_DEFLATED) as archive:
                for directory in plan.folders:
                    archive.write(folder / directory, f"{plan.root_name}/{directory}")
                for name in plan.paths:
                    archive.write(folder / name, f"{plan.root_name}/{name}")
        if os.path.lexists(target):
            raise ValueError(f"导出位置已存在「{target.name}」，请选择其他位置。")
        staged.rename(target)
    return target

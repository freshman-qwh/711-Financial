"""Suggest project fields from the evidence recorded for its attachments."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from reimbursement.models import EXPENSE_KINDS, KINDS, Attachment

_TAXI = re.compile(r"网约车|打车|出租(?:汽车|车)|滴滴(?!\s*货运)|高德(?!\s*地图)|乘车服务")
_TOLL = re.compile(r"过路费|通行费|通行日期|通行时间")
_LODGING = re.compile(r"酒店|宾馆|住宿|民宿|客栈|水单|宾客账单|入住(?:日|时间)")
_TRAVEL = re.compile(r"机票|航班号|航空运输电子客票|民航电子客票|铁路(?:电子客票|车票)|火车票|高铁票|汽车票")
_PURCHASE = re.compile(r"采购|购物结算|商品总价|电商订单|(?:淘宝|天猫|京东|拼多多)订单")

_FILENAME_DATE = re.compile(r"^[0-9]{4}(?:-[0-9]{2}-[0-9]{2}|[0-9]{4})(?=$|[\s_‐‑–—－-])")
_FILENAME_AMOUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"
_TRAILING_AMOUNT = (
    rf"(?:(?:[¥￥]|CNY|RMB)\s*{_FILENAME_AMOUNT}(?:\.[0-9]{{1,2}})?\s*元?"
    rf"|{_FILENAME_AMOUNT}(?:\.[0-9]{{1,2}})?\s*元|{_FILENAME_AMOUNT}\.[0-9]{{2}}|金额待核)"
)
_TRAILING_VOUCHER = "|".join((
    r"增值税(?:电子)?(?:普通|专用)?发票",
    r"(?:电子|普通|数电|全电)发票",
    r"发票(?:及|与|和)行程单",
    *(re.escape(kind) for kind in KINDS if kind != "其他"),
))
_FILENAME_TRAILER = re.compile(rf"(?:^|[\s_‐‑–—－-]+)(?:{_TRAILING_AMOUNT}|{_TRAILING_VOUCHER})$", re.IGNORECASE)
_GENERIC_FILENAME = re.compile(
    r"[0-9]+(?:[\s_-]+[0-9]+)*|(?:材料|附件|文件|凭证|扫描件|IMG|DSC|SCAN)[\s_-]*[0-9]*", re.IGNORECASE,
)

_BUSINESS_DATE_LABELS = (
    (r"乘车(?:日|时间)|上车时间|用车时间", "乘车日"),
    (r"发车(?:日|时间)|开车(?:日|时间)", "发车日"),
    (r"入住(?:日|时间)", "入住日"),
    (r"(?:乘机|航班|起飞)(?:日|时间)", "乘机日"),
    (r"行程(?:起止|开始)", "行程开始日"),
    (r"行程日期|出行(?:日|时间)", "出行日"),
    (r"通行(?:日期起|开始)|(?:入口|入站)时间", "通行开始日"),
    (r"通行(?:日期止|结束)|(?:出口|出站)时间", "通行结束日"),
    (r"通行(?:日|时间)", "通行日"),
    (r"成交(?:日|时间)", "成交日"),
    (r"下单(?:日|时间)|订单(?:日|时间)", "下单日"),
    (r"交易(?:日|时间)", "交易日"),
)
_DATE_FIELDS = ("expense_date", "invoice_date", "payment_date")


@dataclass(frozen=True, slots=True)
class ExpenseFieldSuggestions:
    """Prefill candidates and the equally ranked dates that need review."""

    date: str = ""
    date_source: str = ""
    conflicting_dates: tuple[str, ...] = ()
    kind: str = ""


def attachment_recognition_text(attachment: Attachment) -> str:
    """Read searchable OCR snippets without reopening the attachment."""
    result = attachment.recognition or {}
    evidence = result.get("evidence") or {}
    snippets = (result.get("title"), result.get("kind"), *(entry.get("text") for entry in evidence.values()))
    return "\n".join(text for text in snippets if isinstance(text, str))


def has_taxi_evidence(text: str) -> bool:
    """Find a ride-hailing or taxi marker in project or recognition text."""
    return bool(_TAXI.search(text))


def has_toll_evidence(text: str) -> bool:
    """Find a toll marker in project or recognition text."""
    return bool(_TOLL.search(text))


def _kind_from_text(text: str, document_kind: str = "") -> str:
    if has_toll_evidence(text):
        return "交通"
    if has_taxi_evidence(text):
        return "打车"
    if document_kind == "水单" or _LODGING.search(text):
        return "住宿"
    if document_kind == "车票" or _TRAVEL.search(text):
        return "交通"
    if _PURCHASE.search(text):
        return "采购"
    return ""


def title_from_filename(filename: str) -> str:
    """Remove date and voucher naming conventions from an original filename."""
    title = Path(filename).stem.strip()
    if leading_date := _FILENAME_DATE.match(title):
        try:
            date.fromisoformat(leading_date.group())
        except ValueError:
            pass
        else:
            title = title[leading_date.end():].lstrip(" _‐‑–—－-\t")
    while trailer := _FILENAME_TRAILER.search(title):
        title = title[:trailer.start()].rstrip()
    return title


def _attachment_kind(attachment: Attachment) -> str:
    recognized = attachment.recognition or {}
    return attachment.kind or recognized.get("kind") or ""


def _suggest_attachment_kind(attachment: Attachment) -> str:
    recognized_title = (attachment.recognition or {}).get("title") or ""
    document_kind = _attachment_kind(attachment)
    kind = _kind_from_text(recognized_title, document_kind) or _kind_from_text(attachment_recognition_text(attachment))
    return kind or _kind_from_text(title_from_filename(attachment.original_name))


def suggest_expense_title(attachments: Iterable[Attachment]) -> str:
    """Pick a meaningful title from OCR or a consistent primary-voucher filename."""
    items = tuple(attachments)
    recognized_titles = {
        title.strip() for item in items if isinstance(title := (item.recognition or {}).get("title"), str)
        and title.strip() and title.strip() not in KINDS
    }
    specific_titles = recognized_titles.difference(EXPENSE_KINDS)
    if len(specific_titles) == 1:
        return next(iter(specific_titles))

    primary = [item for item in items if _attachment_kind(item) == "发票"] or items
    filenames = {title for item in primary if (title := title_from_filename(item.original_name))}
    filename = next(iter(filenames)) if len(filenames) == 1 else ""
    filename_kind = _kind_from_text(filename)
    recognized_kinds = {_kind_from_text(title) for title in recognized_titles} - {""}
    if filename and not _GENERIC_FILENAME.fullmatch(filename) and (
        not recognized_titles or filename_kind in recognized_kinds
    ):
        return filename
    if len(recognized_titles) == 1:
        return next(iter(recognized_titles))
    return ""


def _business_date_source(result: dict, document_kind: str) -> tuple[int, str]:
    snippet = ((result.get("evidence") or {}).get("expense_date") or {}).get("text") or ""
    for rank, (label, name) in enumerate(_BUSINESS_DATE_LABELS):
        if re.search(label, snippet):
            if name in {"乘车日", "行程开始日", "出行日"} and "行程单" in (result.get("document_kinds") or ()):
                document_kind = "行程单"
            return rank, f"来自{document_kind or '附件'}{name}"
    if result.get("title") == "机票" and re.match(r"日期|航班行", snippet):
        return len(_BUSINESS_DATE_LABELS), "来自机票乘机日"
    return len(_BUSINESS_DATE_LABELS), f"来自{document_kind or '附件'}发生日期"


def _valid_iso_date(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def suggest_expense_fields(attachments: Iterable[Attachment], *, title: str = "") -> ExpenseFieldSuggestions:
    """Prefer business dates, then invoice dates, then payment dates across the group."""
    date_groups: dict[str, dict[str, tuple[int, str]]] = {field: {} for field in _DATE_FIELDS}
    kinds = set()
    for attachment in attachments:
        result = attachment.recognition or {}
        document_kind = _attachment_kind(attachment)
        suggested_kind = _suggest_attachment_kind(attachment)
        if suggested_kind:
            kinds.add(suggested_kind)

        sources = {
            "expense_date": _business_date_source(result, document_kind),
            "invoice_date": (0, "来自发票开票日"),
            "payment_date": (0, "来自附件支付日期"),
        }
        for field, group in date_groups.items():
            values = (result.get(field),)
            if field == "expense_date":
                values += tuple(result.get("expense_date_candidates") or ())
            source = sources[field]
            for value in values:
                if _valid_iso_date(value):
                    group[value] = min(group.get(value, source), source)

    # Voucher types such as tickets and hotel folios carry more specific evidence than retail labels.
    kinds = kinds - {"采购"} or kinds
    kind = _kind_from_text(title) or (next(iter(kinds)) if len(kinds) == 1 else "")
    for group in date_groups.values():
        if len(group) > 1:
            return ExpenseFieldSuggestions(conflicting_dates=tuple(sorted(group)), kind=kind)
        if group:
            value, (_, source) = next(iter(group.items()))
            return ExpenseFieldSuggestions(date=value, date_source=source, kind=kind)
    return ExpenseFieldSuggestions(kind=kind)

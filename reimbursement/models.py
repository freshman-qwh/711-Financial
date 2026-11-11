from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

CATEGORIES = ("差旅", "日常", "其他")
STATUSES = ("pending", "included", "archived")
STATUS_LABELS = dict(zip(STATUSES, ("待核对", "已计入", "仅附材料")))
KINDS = ("发票", "行程单", "订单", "支付记录", "发票核验", "水单", "车票", "运单明细", "说明", "其他")
EXPENSE_KINDS = ("打车", "住宿", "交通", "采购", "垫付", "其他")
AMOUNT_MODES = ("legacy", "vouchers", "manual")
ATTACHMENT_ROLES = ("auto", "supporting")
MAX_CENTS = 9_999_999_999


@dataclass(frozen=True, slots=True)
class Batch:
    id: int
    person: str
    unit: str
    date: str


@dataclass(frozen=True, slots=True)
class Trip:
    id: int
    batch_id: int
    name: str
    start_date: str
    end_date: str


@dataclass(frozen=True, slots=True)
class Expense:
    id: int
    batch_id: int
    category: str
    title: str
    date: str
    amount_cents: int | None
    status: str
    trip_id: int | None
    kind: str
    notes: str
    amount_mode: str = "legacy"


@dataclass(frozen=True, slots=True)
class Attachment:
    id: int
    batch_id: int
    category: str
    expense_id: int | None
    original_name: str
    sha256: str
    path: Path
    kind: str
    amount_cents: int | None
    invoice_number: str
    recognition: dict | None
    trip_id: int | None = None
    amount_role: str = "auto"


@dataclass(frozen=True, slots=True)
class Snapshot:
    batch: Batch
    trips: tuple[Trip, ...]
    expenses: tuple[Expense, ...]
    attachments: tuple[Attachment, ...]


def voucher_total_cents(
    vouchers: Iterable[Attachment | Mapping[str, str | int | None]], *, min_items: int = 1,
) -> int | None:
    """Sum distinct invoices and tickets, or suggest the amount of a single supporting voucher."""
    vouchers = [v for v in vouchers if (
        v.amount_role if isinstance(v, Attachment) else v.get("amount_role", "auto")
    ) != "supporting"]
    payable: list[int] = []
    orders: list[int | None] = []
    invoice_amounts: dict[str, int] = {}
    supporting: list[int] = []
    unclassified = False
    for voucher in vouchers:
        if isinstance(voucher, Attachment):
            kind, cents, number = voucher.kind, voucher.amount_cents, voucher.invoice_number
        else:
            kind, cents, number = voucher.get("kind"), voucher.get("amount_cents"), voucher.get("invoice_number")
        kind = str(kind or "")
        number = "".join(str(number or "").split()).upper()
        invoice = ("发票" in kind and "核验" not in kind) or (not kind and bool(number))
        if invoice or kind == "车票":
            if type(cents) is not int or not 0 <= cents <= MAX_CENTS:
                return None
            if invoice and number:
                previous = invoice_amounts.get(number)
                if previous is not None and previous != cents:
                    return None
                invoice_amounts[number] = cents
            else:
                payable.append(cents)
        elif not kind and len(vouchers) > 1:
            unclassified = True
        elif kind == "订单":
            orders.append(cents)
        elif type(cents) is int and 0 <= cents <= MAX_CENTS and kind != "发票核验":
            supporting.append(cents)
    payable.extend(invoice_amounts.values())
    if payable:
        total = sum(payable)
        return total if not unclassified and len(payable) >= min_items and total <= MAX_CENTS else None
    if orders:
        if unclassified or len(orders) < min_items or any(type(c) is not int or not 0 <= c <= MAX_CENTS for c in orders):
            return None
        total = sum(orders)
        return total if total <= MAX_CENTS else None
    if len(vouchers) == len(supporting) == min_items == 1:
        return supporting[0]
    return None


def parse_cents(text: str) -> int | None:
    if not text.strip():
        return None
    try:
        value = Decimal(text.strip())
        if not value.is_finite() or value < 0 or value > Decimal("99999999.99"):
            raise InvalidOperation
        cents = value * 100
        if cents != cents.to_integral_value():
            raise InvalidOperation
        return int(cents)
    except InvalidOperation as error:
        raise ValueError("请输入有效的人民币金额，最多保留两位小数。") from error


def money(cents: int | None) -> str:
    return "" if cents is None else f"{Decimal(cents) / 100:.2f}"

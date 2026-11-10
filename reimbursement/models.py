from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

CATEGORIES = ("差旅", "日常", "其他")
STATUSES = ("pending", "included", "archived")
STATUS_LABELS = dict(zip(STATUSES, ("待核对", "已计入", "仅归档")))
KINDS = ("发票", "行程单", "订单", "支付记录", "发票核验", "水单", "车票", "运单明细", "说明", "其他")
EXPENSE_KINDS = ("打车", "住宿", "交通", "采购", "垫付", "其他")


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


@dataclass(frozen=True, slots=True)
class Snapshot:
    batch: Batch
    trips: tuple[Trip, ...]
    expenses: tuple[Expense, ...]
    attachments: tuple[Attachment, ...]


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

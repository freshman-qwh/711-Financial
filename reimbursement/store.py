from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date as calendar_date
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from typing import Any
from unicodedata import normalize

from .importing import VOUCHER_SUFFIXES
from .models import (
    AMOUNT_MODES, ATTACHMENT_ROLES, MAX_CENTS, Attachment, Batch, CATEGORIES, Expense, Snapshot, STATUSES, Trip, voucher_total_cents,
)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    person TEXT NOT NULL,
    unit TEXT NOT NULL,
    date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    amount_cents INTEGER,
    status TEXT NOT NULL,
    trip_id INTEGER REFERENCES trips(id),
    kind TEXT NOT NULL,
    notes TEXT NOT NULL,
    amount_mode TEXT NOT NULL DEFAULT 'legacy'
);
CREATE TABLE IF NOT EXISTS attachments (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    category TEXT NOT NULL,
    expense_id INTEGER REFERENCES expenses(id) ON DELETE SET NULL,
    original_name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    blob_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    amount_cents INTEGER,
    invoice_number TEXT NOT NULL DEFAULT '',
    recognition TEXT,
    trip_id INTEGER REFERENCES trips(id),
    amount_role TEXT NOT NULL DEFAULT 'auto',
    UNIQUE (batch_id, sha256)
);
CREATE INDEX IF NOT EXISTS trips_batch ON trips(batch_id);
CREATE INDEX IF NOT EXISTS expenses_batch ON expenses(batch_id);
CREATE INDEX IF NOT EXISTS attachments_expense ON attachments(expense_id);
CREATE INDEX IF NOT EXISTS attachments_blob ON attachments(blob_name);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
PRAGMA user_version = 3;
"""

_TABLE_LABELS = {"batches": "批次", "trips": "行程", "expenses": "费用", "attachments": "凭证"}
_EXPENSE_FIELDS = {"category", "title", "date", "amount_cents", "status", "trip_id", "kind", "notes", "amount_mode"}
_ATTACHMENT_FIELDS = {
    "category", "expense_id", "trip_id", "kind", "amount_cents", "invoice_number", "recognition", "amount_role",
}
_VOUCHER_FIELDS = {"kind", "amount_cents", "invoice_number", "amount_role"}


@dataclass(frozen=True, slots=True)
class PendingExpenseDraft:
    category: str
    title: str
    date: str
    kind: str
    attachments: tuple[Attachment, ...]
    trip_id: int | None = None
    notes: str = ""


def _text(value: str, label: str, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label}应为文本")
    value = value.strip()
    if required and not value:
        raise ValueError(f"请填写{label}")
    return value


def _date(value: str, label: str, *, required: bool = False) -> str:
    value = _text(value, label, required=required)
    if not value:
        return ""
    try:
        normalized = calendar_date.fromisoformat(value).isoformat()
    except ValueError as error:
        raise ValueError(f"{label}无效，请使用 YYYY-MM-DD") from error
    if value not in (normalized, normalized.replace("-", "")):
        raise ValueError(f"{label}无效，请使用 YYYY-MM-DD")
    return normalized


def _category(category: str) -> str:
    if category not in CATEGORIES:
        raise ValueError("请选择差旅、日常或其他")
    return category


def _cents(value: int | None) -> int | None:
    if value is not None and (type(value) is not int or not 0 <= value <= MAX_CENTS):
        raise ValueError("金额应为 0 到 99999999.99 元，最多保留两位小数")
    return value


def _recognition_json(value: dict[str, Any] | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("识别结果格式无效")
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("识别结果格式无效") from error


class Store:
    """SQLite ledger and an app-owned copy of each imported file."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self._files = self.root / "attachments"
        self._files.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.root / "ledger.sqlite3", isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self._db.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
            elif version == 1:
                with self._transaction():
                    if self._db.execute("PRAGMA user_version").fetchone()[0] == 1:
                        self._db.execute("ALTER TABLE expenses ADD COLUMN amount_mode TEXT NOT NULL DEFAULT 'legacy'")
                        self._db.execute("PRAGMA user_version = 2")
            elif version not in (2, 3):
                raise ValueError("此台账由更新版本创建，请升级工具后再打开")
            with self._transaction():
                if self._db.execute("PRAGMA user_version").fetchone()[0] == 2:
                    self._db.execute("ALTER TABLE attachments ADD COLUMN amount_role TEXT NOT NULL DEFAULT 'auto'")
                    self._db.execute("PRAGMA user_version = 3")
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[None]:
        if self._db.in_transaction:
            # Composite writes own the outer transaction and propagate failures.
            yield
            return
        with self._db:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield

    def _row(self, table: str, id: int) -> sqlite3.Row:
        label = _TABLE_LABELS[table]
        row = self._db.execute(f"SELECT * FROM {table} WHERE id = ?", (id,)).fetchone()
        if row is None:
            raise ValueError(f"{label}不存在，请刷新后重试")
        return row

    def _batch_rows(self, table: str, batch_id: int) -> list[sqlite3.Row]:
        return self._db.execute(
            f"SELECT * FROM {table} WHERE batch_id = ? ORDER BY id", (batch_id,),
        ).fetchall()

    def _attachment(self, row: sqlite3.Row) -> Attachment:
        values = dict(row)
        values["path"] = self._files / values.pop("blob_name")
        values["recognition"] = json.loads(values["recognition"]) if values["recognition"] else None
        return Attachment(**values)

    def list_batches(self) -> list[Batch]:
        return [
            Batch(**dict(row))
            for row in self._db.execute("SELECT * FROM batches ORDER BY date DESC, id DESC")
        ]

    def create_batch(self, person: str, unit: str, date: str) -> Batch:
        values = self._batch_fields(person, unit, date)
        with self._transaction():
            cursor = self._db.execute("INSERT INTO batches (person, unit, date) VALUES (?, ?, ?)", values)
            return Batch(**dict(self._row("batches", cursor.lastrowid)))

    def update_batch(self, id: int, *, person: str, unit: str, date: str) -> Batch:
        values = self._batch_fields(person, unit, date)
        with self._transaction():
            self._db.execute("UPDATE batches SET person = ?, unit = ?, date = ? WHERE id = ?", (*values, id))
            return Batch(**dict(self._row("batches", id)))

    def delete_batch(self, id: int) -> None:
        with self._transaction():
            self._row("batches", id)
            blobs = [row["blob_name"] for row in self._batch_rows("attachments", id)]
            self._db.execute("DELETE FROM attachments WHERE batch_id = ?", (id,))
            self._db.execute("DELETE FROM expenses WHERE batch_id = ?", (id,))
            self._db.execute("DELETE FROM trips WHERE batch_id = ?", (id,))
            self._db.execute("DELETE FROM batches WHERE id = ?", (id,))
        self._remove_unused_blobs(blobs)

    @staticmethod
    def _batch_fields(person: str, unit: str, date: str) -> tuple[str, str, str]:
        return (
            _text(person, "报销人", required=True),
            _text(unit, "报销单位", required=True),
            _date(date, "提交日期", required=True),
        )

    def snapshot(self, batch_id: int) -> Snapshot:
        with self._transaction(write=False):
            return Snapshot(
                batch=Batch(**dict(self._row("batches", batch_id))),
                trips=tuple(Trip(**dict(row)) for row in self._batch_rows("trips", batch_id)),
                expenses=tuple(Expense(**dict(row)) for row in self._batch_rows("expenses", batch_id)),
                attachments=tuple(self._attachment(row) for row in self._batch_rows("attachments", batch_id)),
            )

    @staticmethod
    def _trip_fields(name: str, start_date: str, end_date: str) -> tuple[str, str, str]:
        name = _text(name, "行程名称", required=True)
        start_date = _date(start_date, "出发日期", required=True)
        end_date = _date(end_date, "结束日期", required=True)
        if start_date > end_date:
            raise ValueError("出发日期应早于或等于结束日期")
        return name, start_date, end_date

    def create_trip(self, batch_id: int, name: str, start_date: str, end_date: str) -> Trip:
        values = self._trip_fields(name, start_date, end_date)
        with self._transaction():
            self._row("batches", batch_id)
            cursor = self._db.execute(
                "INSERT INTO trips (batch_id, name, start_date, end_date) VALUES (?, ?, ?, ?)",
                (batch_id, *values),
            )
            return Trip(**dict(self._row("trips", cursor.lastrowid)))

    def update_trip(self, id: int, *, name: str, start_date: str, end_date: str) -> Trip:
        values = self._trip_fields(name, start_date, end_date)
        with self._transaction():
            self._db.execute(
                "UPDATE trips SET name = ?, start_date = ?, end_date = ? WHERE id = ?", (*values, id),
            )
            return Trip(**dict(self._row("trips", id)))

    def _validate_trip(self, batch_id: int, category: str, trip_id: int | None) -> None:
        if trip_id is None:
            return
        if category != "差旅":
            raise ValueError("请选择差旅后再关联行程")
        if self._row("trips", trip_id)["batch_id"] != batch_id:
            raise ValueError("请选择当前批次的行程")

    def _validate_expense(self, batch_id: int, values: dict[str, Any]) -> dict[str, Any]:
        category = _category(values["category"])
        status = values["status"]
        if status not in STATUSES:
            raise ValueError("请选择待核对、已计入或仅附材料（不计金额）")
        if values["amount_mode"] not in AMOUNT_MODES:
            raise ValueError("请选择按凭证合计或手动申报")
        included = status == "included"
        title = _text(values["title"], "项目名称", required=included)
        date = _date(values["date"], "发生日期", required=included)
        amount_cents = _cents(values["amount_cents"])
        if included and amount_cents is None:
            if values["amount_mode"] == "vouchers":
                raise ValueError("暂不能按凭证合计，请核对凭证类型、号码和金额，或填写手动申报金额")
            raise ValueError("计入前请填写申报金额")
        self._validate_trip(batch_id, category, values["trip_id"])
        return {
            **values,
            "category": category,
            "title": title,
            "date": date,
            "amount_cents": amount_cents,
            "kind": _text(values["kind"], "费用类型"),
            "notes": _text(values["notes"], "备注"),
        }

    def create_expense(
        self,
        batch_id: int,
        category: str,
        *,
        title: str = "",
        date: str = "",
        amount_cents: int | None = None,
        status: str = "pending",
        trip_id: int | None = None,
        kind: str = "",
        notes: str = "",
        amount_mode: str = "manual",
    ) -> Expense:
        with self._transaction():
            self._row("batches", batch_id)
            values = self._validate_expense(batch_id, {
                "category": category,
                "title": title,
                "date": date,
                "amount_cents": None if amount_mode == "vouchers" else amount_cents,
                "status": status,
                "trip_id": trip_id,
                "kind": kind,
                "notes": notes,
                "amount_mode": amount_mode,
            })
            cursor = self._db.execute(
                """INSERT INTO expenses (batch_id, category, title, date, amount_cents, status, trip_id,
                                         kind, notes, amount_mode)
                   VALUES (:batch_id, :category, :title, :date, :amount_cents, :status, :trip_id,
                           :kind, :notes, :amount_mode)""",
                {"batch_id": batch_id, **values},
            )
            return Expense(**dict(self._row("expenses", cursor.lastrowid)))

    def update_expense(self, id: int, **fields: Any) -> Expense:
        if fields.keys() - _EXPENSE_FIELDS:
            raise ValueError("费用修改包含未知字段")
        with self._transaction():
            row = self._row("expenses", id)
            values = {key: fields.get(key, row[key]) for key in _EXPENSE_FIELDS}
            if "amount_cents" in fields and "amount_mode" not in fields and fields["amount_cents"] != row["amount_cents"]:
                values["amount_mode"] = "manual"
            if values["amount_mode"] == "vouchers":
                values["amount_cents"] = self._expense_voucher_total(id)
            if values["category"] != "差旅" and "trip_id" not in fields:
                values["trip_id"] = None
            if (
                row["status"] == "included"
                and "status" not in fields
                and values["amount_cents"] != row["amount_cents"]
            ):
                values["status"] = "pending"
            values = self._validate_expense(row["batch_id"], values)
            self._db.execute(
                """UPDATE expenses SET category = :category, title = :title, date = :date,
                   amount_cents = :amount_cents, status = :status, trip_id = :trip_id,
                   kind = :kind, notes = :notes, amount_mode = :amount_mode WHERE id = :id""",
                {"id": id, **values},
            )
            if values["category"] != row["category"]:
                self._db.execute(
                    "UPDATE attachments SET category = ? WHERE expense_id = ?", (values["category"], id),
                )
            return Expense(**dict(self._row("expenses", id)))

    def delete_expense(self, id: int) -> None:
        with self._transaction():
            self._row("expenses", id)
            self._db.execute("DELETE FROM expenses WHERE id = ?", (id,))

    def _ungrouped_rows(self, batch_id: int, category: str, ids: Iterable[int]) -> list[sqlite3.Row]:
        rows = [self._row("attachments", id) for id in dict.fromkeys(ids)]
        if any(
            row["batch_id"] != batch_id or row["category"] != category or row["expense_id"] is not None
            for row in rows
        ):
            raise ValueError("请选择当前分类中尚未归到费用的材料")
        return rows

    def group_attachments(
        self, batch_id: int, category: str, attachment_ids: list[int], expense_id: int | None = None,
    ) -> Expense:
        """Attach selected materials as one operation, creating a draft if needed."""
        with self._transaction():
            rows = self._ungrouped_rows(batch_id, category, attachment_ids)
            if not rows:
                raise ValueError("请选择当前分类中尚未归到费用的材料")
            if expense_id is None:
                trip_ids = {row["trip_id"] for row in rows if row["trip_id"] is not None}
                trip_id = next(iter(trip_ids)) if len(trip_ids) == 1 else None
                expense = self.create_expense(batch_id, category, trip_id=trip_id, amount_mode="vouchers")
            else:
                expense = Expense(**dict(self._row("expenses", expense_id)))
                if expense.batch_id != batch_id or expense.category != category:
                    raise ValueError("请选择当前分类中的费用")
            self._promote_matching_legacy(expense.id)
            for row in rows:
                self._update_attachment(row["id"], reconcile=False, expense_id=expense.id, trip_id=None)
            self._reconcile_expense_vouchers(expense.id)
            return Expense(**dict(self._row("expenses", expense.id)))

    def create_expense_with_vouchers(
        self, batch_id: int, category: str, vouchers: dict[int, dict[str, Any]], *,
        pending_ocr_ids: Collection[int] | None = None, **fields: Any,
    ) -> Expense:
        """Create the expense and vouchers together, checking confirmation if OCR IDs are supplied."""
        with self._transaction():
            self._ungrouped_rows(batch_id, category, vouchers)
            expense = self.create_expense(batch_id, category)
            for id, values in vouchers.items():
                voucher_fields = self._voucher_fields(values)
                self._update_attachment(
                    id, reconcile=False, expense_id=expense.id, trip_id=None, **voucher_fields,
                )
            fields.setdefault("amount_mode", "vouchers" if vouchers and fields.get("amount_cents") is None else "manual")
            return self._save_expense_fields(expense.id, fields, pending_ocr_ids)

    def create_pending_expenses(
        self, batch_id: int, drafts: Iterable[PendingExpenseDraft], *, discard_duplicates: Iterable[Attachment] = (),
    ) -> tuple[Expense, ...]:
        """Apply the selected groups and remove explicitly discarded loose copies in one transaction."""
        created = []
        discarded_blobs = []
        with self._transaction():
            for draft in drafts:
                attachments = {item.id: item for item in draft.attachments}
                rows = self._ungrouped_rows(batch_id, draft.category, attachments)
                if not rows:
                    raise ValueError("项目未包含待整理附件。")
                if any(row["trip_id"] is not None for row in rows):
                    raise ValueError("附件已关联行程，请刷新智能归组建议。")
                if any(row["sha256"] != attachments[row["id"]].sha256 for row in rows):
                    raise ValueError("附件已变更，请刷新智能归组建议。")
                vouchers = {item.id: dict(kind=item.kind, amount_cents=item.amount_cents, invoice_number=item.invoice_number,
                                          amount_role=item.amount_role) for item in attachments.values()}
                created.append(self.create_expense_with_vouchers(
                    batch_id, draft.category, vouchers, title=draft.title, date=draft.date,
                    kind=draft.kind, notes=draft.notes, trip_id=draft.trip_id, status="pending", amount_mode="vouchers",
                ))
            for item in discard_duplicates:
                row = self._row("attachments", item.id)
                if (row["batch_id"] != batch_id or row["sha256"] != item.sha256
                        or row["expense_id"] is not None or row["trip_id"] is not None):
                    raise ValueError("待移除的重复散页已变更或已归属，请刷新智能归组建议。")
                discarded_blobs.append(row["blob_name"])
                self._delete_attachment_row(row)
        if discarded_blobs and not self._db.in_transaction:
            # A failed blob sweep must not turn a committed batch edit into a reported failure.
            with suppress(sqlite3.Error):
                self._remove_unused_blobs(discarded_blobs)
        return tuple(created)

    def save_expense_with_vouchers(
        self, expense_id: int, vouchers: dict[int, dict[str, Any]], *,
        pending_ocr_ids: Collection[int] | None = None, **fields: Any,
    ) -> Expense:
        """Save both parts together, checking confirmation if OCR IDs are supplied."""
        with self._transaction():
            for id, values in vouchers.items():
                if self._row("attachments", id)["expense_id"] != expense_id:
                    raise ValueError("凭证已移出此费用，请重新核对")
                self.update_attachment(id, **self._voucher_fields(values))
            return self._save_expense_fields(expense_id, fields, pending_ocr_ids)

    def _save_expense_fields(
        self, expense_id: int, fields: dict[str, Any], pending_ocr_ids: Collection[int] | None,
    ) -> Expense:
        if pending_ocr_ids is not None and fields.get("status") == "included":
            self._validate_confirmation(expense_id, fields, pending_ocr_ids)
        return self.update_expense(expense_id, **fields)

    def _validate_confirmation(
        self, expense_id: int, fields: dict[str, Any], pending_ocr_ids: Collection[int],
    ) -> None:
        expense = self._row("expenses", expense_id)
        if fields.get("category", expense["category"]) == "差旅" and fields.get("trip_id", expense["trip_id"]) is None:
            raise ValueError("请为这个差旅项目选择或新建行程。")
        rows = self._expense_voucher_rows(expense_id)
        waiting = [row["original_name"] for row in rows if row["id"] in pending_ocr_ids]
        if waiting:
            raise ValueError(f"附件仍在识别中（{'、'.join(waiting)}），请等待识别完成。")

        amounts_by_number = {}
        for row in rows:
            number = "".join(normalize("NFKC", row["invoice_number"]).split()).upper()
            if row["kind"] not in ("发票", "") or not number or row["amount_role"] == "supporting":
                continue
            cents = row["amount_cents"]
            if cents is not None and amounts_by_number.setdefault(number, cents) != cents:
                raise ValueError(f"同一发票号码 {number} 对应的附件金额不一致，请核对附件。")

        if fields.get("amount_mode", expense["amount_mode"]) == "legacy":
            total = voucher_total_cents(dict(row) for row in rows)
            claim = fields.get("amount_cents", expense["amount_cents"])
            if total is not None and claim is not None and total != claim:
                raise ValueError("申报金额与附件合计不一致，请选择「按附件合计」或「保留申报金额」。")

    @staticmethod
    def _voucher_fields(values: dict[str, Any]) -> dict[str, Any]:
        fields = {key: value for key, value in values.items() if key != "trip_id"}
        if fields.keys() - _VOUCHER_FIELDS:
            raise ValueError("凭证修改包含未知字段")
        return fields

    def _expense_voucher_rows(self, expense_id: int) -> list[sqlite3.Row]:
        return self._db.execute(
            "SELECT id, original_name, kind, amount_cents, invoice_number, amount_role "
            "FROM attachments WHERE expense_id = ? ORDER BY id", (expense_id,),
        ).fetchall()

    def _expense_voucher_total(self, expense_id: int) -> int | None:
        return voucher_total_cents(dict(row) for row in self._expense_voucher_rows(expense_id))

    def _promote_matching_legacy(self, *expense_ids: int | None) -> None:
        for expense_id in dict.fromkeys(expense_ids):
            if expense_id is None:
                continue
            expense = self._row("expenses", expense_id)
            if expense["amount_mode"] != "legacy" or expense["amount_cents"] is None:
                continue
            if expense["amount_cents"] == self._expense_voucher_total(expense_id):
                self._db.execute("UPDATE expenses SET amount_mode = 'vouchers' WHERE id = ?", (expense_id,))

    def _reconcile_expense_vouchers(self, *expense_ids: int | None) -> None:
        for expense_id in dict.fromkeys(expense_ids):
            if expense_id is None:
                continue
            expense = self._row("expenses", expense_id)
            cents = self._expense_voucher_total(expense_id) if expense["amount_mode"] == "vouchers" else expense["amount_cents"]
            status = "pending" if expense["status"] == "included" else expense["status"]
            self._db.execute("UPDATE expenses SET amount_cents = ?, status = ? WHERE id = ?", (cents, status, expense_id))

    def _attachment_category(
        self, batch_id: int, category: str, expense_id: int | None, trip_id: int | None,
    ) -> str:
        if expense_id is not None:
            if trip_id is not None:
                raise ValueError("请选择归到费用或归到行程")
            expense = self._row("expenses", expense_id)
            if expense["batch_id"] != batch_id:
                raise ValueError("请选择当前批次的费用")
            return expense["category"]
        category = _category(category)
        self._validate_trip(batch_id, category, trip_id)
        return category

    def import_file(
        self, batch_id: int, category: str, source: Path, expense_id: int | None = None,
    ) -> tuple[Attachment, bool]:
        source = Path(source)
        suffix = source.suffix.lower()
        if suffix not in VOUCHER_SUFFIXES:
            raise ValueError("请选择 PDF、JPG 或 PNG 文件")
        self._row("batches", batch_id)
        category = self._attachment_category(batch_id, category, expense_id, None)

        digest = hashlib.sha256()
        staged = None
        try:
            with source.open("rb") as original:
                with NamedTemporaryFile(dir=self._files, prefix=".import-", delete=False) as copy:
                    staged = Path(copy.name)
                    for chunk in iter(lambda: original.read(1024 * 1024), b""):
                        digest.update(chunk)
                        copy.write(chunk)
            sha256 = digest.hexdigest()
            with self._transaction():
                category = self._attachment_category(batch_id, category, expense_id, None)
                existing = self._db.execute(
                    "SELECT * FROM attachments WHERE batch_id = ? AND sha256 = ?", (batch_id, sha256),
                ).fetchone()
                if existing is not None:
                    attachment = self._attachment(existing)
                    if not attachment.path.is_file():
                        staged.replace(attachment.path)
                    return attachment, False

                blob_name = sha256 + suffix
                blob_path = self._files / blob_name
                if not blob_path.is_file():
                    staged.replace(blob_path)
                self._promote_matching_legacy(expense_id)
                cursor = self._db.execute(
                    """INSERT INTO attachments (batch_id, category, expense_id, original_name, sha256, blob_name)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (batch_id, category, expense_id, source.name, sha256, blob_name),
                )
                self._reconcile_expense_vouchers(expense_id)
                return self._attachment(self._row("attachments", cursor.lastrowid)), True
        except OSError as error:
            raise ValueError(f"无法导入「{source.name}」。请检查文件可读且本地存储空间充足。") from error
        finally:
            if staged is not None:
                with suppress(OSError):
                    staged.unlink(missing_ok=True)

    def update_attachment(self, id: int, **fields: Any) -> Attachment:
        return self._update_attachment(id, reconcile=True, **fields)

    def _update_attachment(self, id: int, *, reconcile: bool, **fields: Any) -> Attachment:
        if fields.keys() - _ATTACHMENT_FIELDS:
            raise ValueError("凭证修改包含未知字段")
        with self._transaction():
            row = self._row("attachments", id)
            values = {key: fields.get(key, row[key]) for key in _ATTACHMENT_FIELDS}
            if fields.get("expense_id") is not None and "trip_id" not in fields:
                values["trip_id"] = None
            if fields.get("trip_id") is not None:
                if "expense_id" not in fields:
                    values["expense_id"] = None
                if "category" not in fields:
                    values["category"] = "差旅"
            elif fields.get("category", row["category"]) != "差旅" and "trip_id" not in fields:
                values["trip_id"] = None

            values["category"] = self._attachment_category(
                row["batch_id"], values["category"], values["expense_id"], values["trip_id"],
            )
            values["kind"] = _text(values["kind"], "凭证类型")
            values["amount_cents"] = _cents(values["amount_cents"])
            if values["amount_role"] not in ATTACHMENT_ROLES:
                raise ValueError("请选择自动判断金额或补充材料（不计金额）")
            values["invoice_number"] = "".join(_text(values["invoice_number"], "发票号码").split()).upper()
            if "recognition" in fields:
                values["recognition"] = _recognition_json(values["recognition"])
            expenses = (row["expense_id"], values["expense_id"])
            changed_membership = expenses[0] != expenses[1]
            if reconcile and changed_membership:
                self._promote_matching_legacy(*expenses)
            self._db.execute(
                """UPDATE attachments SET category = :category, expense_id = :expense_id, trip_id = :trip_id,
                   kind = :kind, amount_cents = :amount_cents, invoice_number = :invoice_number,
                   recognition = :recognition, amount_role = :amount_role WHERE id = :id""",
                {"id": id, **values},
            )
            if reconcile and (changed_membership or any(values[key] != row[key] for key in _VOUCHER_FIELDS)):
                self._reconcile_expense_vouchers(*expenses)
            return self._attachment(self._row("attachments", id))

    def remove_attachment(self, id: int) -> None:
        with self._transaction():
            row = self._row("attachments", id)
            self._delete_attachment_row(row)
        self._remove_unused_blobs([row["blob_name"]])

    def _delete_attachment_row(self, row: sqlite3.Row) -> None:
        self._promote_matching_legacy(row["expense_id"])
        self._db.execute("DELETE FROM attachments WHERE id = ?", (row["id"],))
        self._reconcile_expense_vouchers(row["expense_id"])

    def _remove_unused_blobs(self, names: Iterable[str]) -> None:
        # Only remove an app-owned blob after committing the row removal and
        # checking that a concurrent import or another batch does not use it.
        with self._transaction():
            for name in set(names):
                still_used = self._db.execute(
                    "SELECT 1 FROM attachments WHERE blob_name = ? LIMIT 1", (name,),
                ).fetchone()
                if still_used is None and Path(name).name == name:
                    with suppress(OSError):
                        (self._files / name).unlink(missing_ok=True)

    def get_setting(self, key: str, default: str = "") -> str:
        row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        self._db.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
            (_text(key, "设置名称", required=True), _text(value, "设置值")),
        )

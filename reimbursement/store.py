from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import date as calendar_date
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from typing import Any

from .models import Attachment, Batch, CATEGORIES, Expense, Snapshot, STATUSES, Trip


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
    notes TEXT NOT NULL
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
PRAGMA user_version = 1;
"""

_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png"}
_TABLE_LABELS = {"batches": "批次", "trips": "行程", "expenses": "费用", "attachments": "凭证"}
_EXPENSE_FIELDS = {"category", "title", "date", "amount_cents", "status", "trip_id", "kind", "notes"}
_ATTACHMENT_FIELDS = {
    "category", "expense_id", "trip_id", "kind", "amount_cents", "invoice_number", "recognition",
}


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
    if value is not None and (type(value) is not int or not 0 <= value <= 9_999_999_999):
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
            elif version != 1:
                raise ValueError("此台账由更新版本创建，请升级工具后再打开")
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _transaction(self, *, write: bool = True) -> Iterator[None]:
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
            raise ValueError("请选择待核对、已计入或仅归档")
        included = status == "included"
        title = _text(values["title"], "费用事项", required=included)
        date = _date(values["date"], "费用日期", required=included)
        amount_cents = _cents(values["amount_cents"])
        if included and amount_cents is None:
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
    ) -> Expense:
        with self._transaction():
            self._row("batches", batch_id)
            values = self._validate_expense(batch_id, {
                "category": category,
                "title": title,
                "date": date,
                "amount_cents": amount_cents,
                "status": status,
                "trip_id": trip_id,
                "kind": kind,
                "notes": notes,
            })
            cursor = self._db.execute(
                """INSERT INTO expenses (batch_id, category, title, date, amount_cents, status, trip_id, kind, notes)
                   VALUES (:batch_id, :category, :title, :date, :amount_cents, :status, :trip_id, :kind, :notes)""",
                {"batch_id": batch_id, **values},
            )
            return Expense(**dict(self._row("expenses", cursor.lastrowid)))

    def update_expense(self, id: int, **fields: Any) -> Expense:
        if fields.keys() - _EXPENSE_FIELDS:
            raise ValueError("费用修改包含未知字段")
        with self._transaction():
            row = self._row("expenses", id)
            values = {key: fields.get(key, row[key]) for key in _EXPENSE_FIELDS}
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
                   kind = :kind, notes = :notes WHERE id = :id""",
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
        if suffix not in _SUFFIXES:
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
                cursor = self._db.execute(
                    """INSERT INTO attachments (batch_id, category, expense_id, original_name, sha256, blob_name)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (batch_id, category, expense_id, source.name, sha256, blob_name),
                )
                return self._attachment(self._row("attachments", cursor.lastrowid)), True
        except OSError as error:
            raise ValueError(f"无法导入「{source.name}」。请检查文件可读且本地存储空间充足。") from error
        finally:
            if staged is not None:
                with suppress(OSError):
                    staged.unlink(missing_ok=True)

    def update_attachment(self, id: int, **fields: Any) -> Attachment:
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
            values["invoice_number"] = "".join(_text(values["invoice_number"], "发票号码").split()).upper()
            if "recognition" in fields:
                values["recognition"] = _recognition_json(values["recognition"])
            self._db.execute(
                """UPDATE attachments SET category = :category, expense_id = :expense_id, trip_id = :trip_id,
                   kind = :kind, amount_cents = :amount_cents, invoice_number = :invoice_number,
                   recognition = :recognition WHERE id = :id""",
                {"id": id, **values},
            )
            has_invoice = self._is_invoice(row) or self._is_invoice(values)
            invoice_changed = any(values[key] != row[key] for key in ("kind", "invoice_number", "amount_cents", "expense_id"))
            if has_invoice and invoice_changed:
                self._unconfirm_expenses(row["expense_id"], values["expense_id"])
            return self._attachment(self._row("attachments", id))

    @staticmethod
    def _is_invoice(attachment: sqlite3.Row | dict[str, Any]) -> bool:
        kind = attachment["kind"]
        return ("发票" in kind and "核验" not in kind) or (not kind and bool(attachment["invoice_number"]))

    def _unconfirm_expenses(self, *ids: int | None) -> None:
        self._db.executemany(
            "UPDATE expenses SET status = 'pending' WHERE id = ? AND status = 'included'",
            ((id,) for id in set(ids) if id is not None),
        )

    def remove_attachment(self, id: int) -> None:
        with self._transaction():
            row = self._row("attachments", id)
            self._db.execute("DELETE FROM attachments WHERE id = ?", (id,))
            if self._is_invoice(row):
                self._unconfirm_expenses(row["expense_id"])

        # Only remove an app-owned blob after committing the row removal and
        # checking that a concurrent import or another batch does not use it.
        with self._transaction():
            still_used = self._db.execute(
                "SELECT 1 FROM attachments WHERE blob_name = ? LIMIT 1", (row["blob_name"],),
            ).fetchone()
            if still_used is None:
                with suppress(OSError):
                    (self._files / row["blob_name"]).unlink(missing_ok=True)

    def get_setting(self, key: str, default: str = "") -> str:
        row = self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        self._db.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT (key) DO UPDATE SET value = excluded.value""",
            (_text(key, "设置名称", required=True), _text(value, "设置值")),
        )

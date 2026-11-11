from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from reimbursement.models import voucher_total_cents
from reimbursement.store import Store


@pytest.fixture
def ledger(tmp_path):
    with closing(Store(tmp_path / "app")) as store:
        yield store


def test_simultaneous_imports_create_one_copy_per_batch(ledger, tmp_path):
    batch = ledger.create_batch("成员", "课题组", "2026-11-10")
    payload = b"synthetic proof"
    paths = [tmp_path / "凭证.pdf", tmp_path / "凭证副本.pdf"]
    for path in paths:
        path.write_bytes(payload)

    def import_proof(path: Path):
        with closing(Store(ledger.root)) as independent:
            return independent.import_file(batch.id, "日常", path)

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.map(import_proof, paths)
    assert first[0].id == second[0].id
    assert sorted((first[1], second[1])) == [False, True]
    assert len(ledger.snapshot(batch.id).attachments) == 1

    another = ledger.create_batch("成员", "课题组", "2026-11-11")
    other_attachment, created = ledger.import_file(another.id, "日常", paths[0])
    assert created and other_attachment.path == first[0].path
    ledger.remove_attachment(first[0].id)
    assert other_attachment.path.read_bytes() == payload
    ledger.remove_attachment(other_attachment.id)
    assert not other_attachment.path.exists()
    assert all(path.read_bytes() == payload for path in paths)


def test_linking_objects_across_batches_is_rejected_without_changes(ledger, tmp_path):
    first = ledger.create_batch("成员", "课题组", "20261110")
    second = ledger.create_batch("成员", "课题组", "20261111")
    trip = ledger.create_trip(second.id, "行程", "20261110", "20261111")
    expense = ledger.create_expense(second.id, "差旅", trip_id=trip.id)
    source = tmp_path / "凭证.pdf"
    source.write_bytes(b"synthetic proof")
    attachment, _ = ledger.import_file(first.id, "差旅", source)

    with pytest.raises(ValueError, match="当前批次的行程"):
        ledger.create_expense(first.id, "差旅", trip_id=trip.id)
    with pytest.raises(ValueError, match="当前批次的费用"):
        ledger.update_attachment(attachment.id, expense_id=expense.id)
    before, after = ledger.snapshot(first.id), ledger.snapshot(second.id)
    assert not before.expenses and before.attachments == (attachment,)
    assert after.expenses == (expense,) and not after.attachments


def test_only_confirmed_financial_edits_reset_status(ledger, tmp_path):
    batch = ledger.create_batch("成员", "课题组", "20261110")
    expense = ledger.create_expense(batch.id, "日常", title="耗材", date="20261110", amount_cents=2000)
    source = tmp_path / "发票.pdf"
    source.write_bytes(b"synthetic proof")
    attachment, _ = ledger.import_file(batch.id, "日常", source, expense.id)
    ledger.update_attachment(attachment.id, kind="发票", amount_cents=2000, invoice_number="12345678")
    ledger.update_expense(expense.id, status="included")
    ledger.update_attachment(attachment.id, recognition={"total_cents": 1999})
    snapshot = ledger.snapshot(batch.id)
    assert snapshot.expenses[0].status == "included"
    assert snapshot.attachments[0].amount_cents == 2000
    assert snapshot.attachments[0].recognition == {"total_cents": 1999}

    ledger.update_attachment(attachment.id, amount_cents=2100)
    assert ledger.snapshot(batch.id).expenses[0].status == "pending"
    confirmed = ledger.update_expense(expense.id, amount_cents=2100, status="included")
    assert confirmed.status == "included"
    assert ledger.update_expense(expense.id, amount_cents=2200).status == "pending"

    ledger.delete_expense(expense.id)
    (loose,) = ledger.snapshot(batch.id).attachments
    assert loose.expense_id is None
    assert loose.path.exists()


def import_voucher(ledger, batch_id, tmp_path, name, category="其他", **fields):
    path = tmp_path / f"{name}.pdf"
    path.write_bytes(name.encode("utf-8"))
    voucher, created = ledger.import_file(batch_id, category, path)
    assert created
    return ledger.update_attachment(voucher.id, **fields)


@pytest.mark.parametrize(
    ("mode", "original_cents", "expected_mode", "expected_cents"),
    [
        ("legacy", 23740, "vouchers", 51116),
        ("legacy", 20000, "legacy", 20000),
        ("manual", 23740, "manual", 23740),
        ("vouchers", None, "vouchers", 51116),
    ],
)
def test_joining_another_invoice_recalculates_only_when_supported(
    ledger, tmp_path, mode, original_cents, expected_mode, expected_cents,
):
    batch = ledger.create_batch("成员", "课题组", "20261110")
    original = import_voucher(
        ledger, batch.id, tmp_path, "原发票", kind="发票", amount_cents=23740, invoice_number="12345678",
    )
    expense = ledger.create_expense_with_vouchers(
        batch.id, "其他", {original.id: {}}, title="出行", date="2026-08-21",
        status="included", amount_mode=mode, amount_cents=original_cents,
    )
    extra = import_voucher(
        ledger, batch.id, tmp_path, "新增发票", kind="发票", amount_cents=27376, invoice_number="87654321",
    )
    changed = ledger.group_attachments(batch.id, "其他", [extra.id], expense.id)
    assert (changed.amount_mode, changed.amount_cents, changed.status) == (expected_mode, expected_cents, "pending")

    confirmed = ledger.save_expense_with_vouchers(expense.id, {}, amount_mode="vouchers", status="included")
    assert confirmed.amount_cents == 51116
    ledger.remove_attachment(extra.id)
    (reopened,) = ledger.snapshot(batch.id).expenses
    assert (reopened.amount_cents, reopened.status) == (23740, "pending")


def test_creating_a_group_rolls_back_vouchers_and_expense_on_failed_confirmation(ledger, tmp_path):
    batch = ledger.create_batch("成员", "课题组", "20261110")
    invoice = import_voucher(ledger, batch.id, tmp_path, "滴滴发票", "差旅")
    itinerary = import_voucher(ledger, batch.id, tmp_path, "滴滴行程单", "差旅")
    trip = ledger.create_trip(batch.id, "市内出行", "2026-09-12", "2026-09-12")
    vouchers = {
        invoice.id: {"kind": "发票", "amount_cents": 25350},
        itinerary.id: {"kind": "行程单", "amount_cents": 25350},
    }
    before = ledger.snapshot(batch.id)
    with pytest.raises(ValueError, match="发生日期"):
        ledger.create_expense_with_vouchers(
            batch.id, "差旅", vouchers, trip_id=trip.id, title="打车", status="included",
        )
    assert ledger.snapshot(batch.id) == before

    expense = ledger.create_expense_with_vouchers(
        batch.id, "差旅", vouchers, trip_id=trip.id, title="打车", date="2026-09-12", status="included",
    )
    assert expense.amount_cents == 25350
    assert all(item.expense_id == expense.id for item in ledger.snapshot(batch.id).attachments)


def test_voucher_total_deduplicates_and_excludes_auxiliary_documents():
    primary = {"kind": "发票", "amount_cents": 23740, "invoice_number": "12345678"}
    duplicate = {**primary, "invoice_number": "1234 5678"}
    extra = {"kind": "发票", "amount_cents": 27376, "invoice_number": "87654321"}
    payment = {"kind": "支付记录", "amount_cents": 51116}
    assert voucher_total_cents([primary, duplicate, extra, payment], min_items=2) == 51116
    assert voucher_total_cents([primary, duplicate], min_items=2) is None
    assert voucher_total_cents([primary, {**duplicate, "amount_cents": 27000}]) is None
    assert voucher_total_cents([primary, {**extra, "amount_cents": None}]) is None


def test_migration_preserves_confirmed_expense_and_marks_amount_origin_as_legacy(tmp_path):
    root = tmp_path / "old-ledger"
    with closing(Store(root)) as ledger:
        batch = ledger.create_batch("成员", "课题组", "20261110")
        ledger.create_expense(
            batch.id, "其他", title="出行", date="2026-08-21", amount_cents=23740, status="included",
        )
    with closing(sqlite3.connect(root / "ledger.sqlite3")) as database:
        database.execute("ALTER TABLE expenses DROP COLUMN amount_mode")
        database.execute("ALTER TABLE attachments DROP COLUMN amount_role")
        database.execute("PRAGMA user_version = 1")

    with closing(Store(root)) as migrated:
        (expense,) = migrated.snapshot(batch.id).expenses
        assert (expense.amount_mode, expense.amount_cents, expense.status) == ("legacy", 23740, "included")

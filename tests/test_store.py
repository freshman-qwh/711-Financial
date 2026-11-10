from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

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

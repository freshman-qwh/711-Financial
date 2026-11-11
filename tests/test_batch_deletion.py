from contextlib import closing
from pathlib import Path
import sqlite3

import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest

from reimbursement import ui
from reimbursement.smoke import write_pdf
from reimbursement.store import Store


def test_delete_batch_removes_owned_records_and_keeps_shared_files(tmp_path):
    with closing(Store(tmp_path / "app")) as store:
        first = store.create_batch("甲", "测试组", "2026-11-10")
        other = store.create_batch("乙", "测试组", "2026-11-11")
        trip = store.create_trip(first.id, "出差", "2026-11-01", "2026-11-03")
        expense = store.create_expense(first.id, "差旅", trip_id=trip.id)
        source = tmp_path / "发票.pdf"
        source.write_bytes(b"shared original")
        shared, _ = store.import_file(first.id, "差旅", source, expense.id)
        store.import_file(other.id, "日常", source)
        unique = tmp_path / "通知.pdf"
        unique.write_bytes(b"unique original")
        exclusive, _ = store.import_file(first.id, "差旅", unique)
        store.update_attachment(exclusive.id, trip_id=trip.id)
        before = store.snapshot(other.id)

        store.delete_batch(first.id)
        assert store.list_batches() == [other]
        assert store.snapshot(other.id) == before
        assert shared.path.read_bytes() == source.read_bytes() == b"shared original"
        assert not exclusive.path.exists() and unique.read_bytes() == b"unique original"
        for table in ("attachments", "expenses", "trips"):
            assert store._batch_rows(table, first.id) == []
        with pytest.raises(ValueError, match="批次不存在"):
            store.delete_batch(first.id)
        store.delete_batch(other.id)
        assert not store.list_batches() and not shared.path.exists()
        empty = store.create_batch("丙", "测试组", "2026-11-12")
        store.delete_batch(empty.id)
        assert not store.list_batches()


def test_batch_delete_failure_rolls_back_before_removing_files(tmp_path):
    with closing(Store(tmp_path / "app")) as store:
        batch = store.create_batch("甲", "测试组", "2026-11-10")
        expense = store.create_expense(batch.id, "日常")
        source = tmp_path / "发票.pdf"
        source.write_bytes(b"proof")
        attachment, _ = store.import_file(batch.id, "日常", source, expense.id)
        before = store.snapshot(batch.id)
        store._db.execute("""CREATE TRIGGER fail_delete BEFORE DELETE ON expenses
                          BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
            store.delete_batch(batch.id)
        assert store.snapshot(batch.id) == before
        assert attachment.path.read_bytes() == source.read_bytes() == b"proof"


def test_batch_delete_confirmation_empty_state_and_late_recognition(qt, tmp_path, monkeypatch):
    with closing(Store(tmp_path / "app")) as store:
        first = store.create_batch("历史成员", "历史组", "2026-11-10")
        recent = store.create_batch("当前成员", "测试组", "2026-11-11")
        source = tmp_path / "发票.pdf"
        write_pdf(source, 1234)
        attachment, _ = store.import_file(first.id, "日常", source)
        window = ui.MainWindow(store, Path("unused"))
        callbacks = []
        monkeypatch.setattr(window, "run_job", lambda action, success, failure, **kwargs: callbacks.append(success))
        dialogs = []

        def answer(confirm):
            dialog = qt.activeModalWidget()
            dialogs.append(dialog.text())
            assert dialog.defaultButton().text() == "取消"
            if confirm:
                next(b for b in dialog.buttons() if b.text() == "删除批次").click()
            else:
                QTest.keyClick(dialog, Qt.Key.Key_Return)

        try:
            window.reload_batches(first.id)
            window.queue_ocr(attachment)
            late_result = callbacks[-1]
            QTimer.singleShot(0, lambda: answer(False))
            window.delete_batch_action.trigger()
            assert len(store.list_batches()) == 2 and window.batch_id == first.id
            assert "历史成员" in dialogs[0] and "1 份附件" in dialogs[0]
            QTimer.singleShot(0, lambda: answer(True))
            window.delete_batch_action.trigger()
            assert window.batch_id == recent.id and not window.ocr_jobs

            # A deleted attachment ID may be reused while its recognition job is still running.
            replacement, _ = store.import_file(recent.id, "其他", source)
            assert replacement.id == attachment.id
            window.queue_ocr(replacement)
            current_result = callbacks[-1]
            late_result({"kind": "订单", "total_cents": 99999})
            assert store.snapshot(recent.id).attachments[0].recognition is None
            assert replacement.id in window.ocr_jobs
            current_result({"kind": "发票", "total_cents": 1234})
            assert store.snapshot(recent.id).attachments[0].recognition["total_cents"] == 1234

            QTimer.singleShot(0, lambda: answer(True))
            window.delete_batch_action.trigger()
            assert window.batch_id is None and window.snapshot is None
            assert window.batch_picker.count() == 0 and not window.delete_batch_action.isEnabled()
            assert not window.new_expense_button.isEnabled() and not window.export_button.isEnabled()
            assert window.detail_tabs.tabText(0) == "开始使用"
        finally:
            window.close()

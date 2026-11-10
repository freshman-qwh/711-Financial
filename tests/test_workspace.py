from pathlib import Path
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from reimbursement import ui
from reimbursement.exporter import build_plan
from reimbursement.store import Store
from reimbursement.smoke import write_pdf


@pytest.fixture(scope="module")
def qt():
    return QApplication.instance() or QApplication(["qt-tests"])


def test_import_recognition_and_move_keep_draft_on_disk(qt, tmp_path, monkeypatch):
    source = tmp_path / "invoice.pdf"
    write_pdf(source, 220)
    original = source.read_bytes()
    monkeypatch.setattr(ui, "recognize", lambda *args, **kwargs: {"kind": "发票", "total_cents": 1234})
    store = Store(tmp_path / "app")
    window = ui.MainWindow(store, Path("unused"))
    try:
        batch = store.create_batch("测试人", "测试组", "2026-11-10")
        window.reload_batches(batch.id)
        window.import_files("日常", [source, source], None)
        deadline = time.monotonic() + 5
        while window.ocr_jobs and time.monotonic() < deadline:
            qt.processEvents()
            time.sleep(0.01)
        assert not window.ocr_jobs
        (item,) = store.snapshot(batch.id).attachments
        assert item.recognition["total_cents"] == 1234
        assert window.current_recognition["total_cents"] == 1234
        assert window.lanes["日常"].count() == 1

        card = store.create_expense(batch.id, "日常", title="测试采购", date="2026-11-10")
        window.refresh(("expense", card.id))
        window.move_items("日常", [("attachment", item.id)], ("expense", card.id))
        assert store.snapshot(batch.id).attachments[0].expense_id == card.id
        assert window.selected == ("expense", card.id)
        store.update_expense(card.id, amount_cents=1234, status="included")
        window.refresh()
        assert "12.34" in window.summary.text()
        window.move_items("其他", [("expense", card.id)], None)
        state = store.snapshot(batch.id)
        assert state.expenses[0].category == "其他"
        assert state.attachments[0].category == "其他"
        assert source.read_bytes() == original
    finally:
        window.close()
        store.close()

    restored = Store(tmp_path / "app")
    try:
        restored.update_expense(card.id, status="archived")
        plan = build_plan(restored.snapshot(batch.id))
        assert plan.total_cents == 0
        assert any(path.startswith("其他-总额-0.00") for path in plan.paths)
    finally:
        restored.close()

from pathlib import Path
import time

from PySide6.QtCore import QDate, QEvent, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QCalendarWidget, QComboBox, QDialog, QLabel, QLineEdit, QPushButton, QWidget

from reimbursement import ui
from reimbursement.exporter import build_plan
from reimbursement.store import Store
from reimbursement.smoke import write_pdf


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
        window.import_files("日常", [source], None)
        deadline = time.monotonic() + 5
        while window.ocr_jobs and time.monotonic() < deadline:
            qt.processEvents()
            time.sleep(0.01)
        assert not window.ocr_jobs
        (item,) = store.snapshot(batch.id).attachments
        assert item.recognition["total_cents"] == 1234
        assert window.current_recognition["total_cents"] == 1234
        assert window.lanes["日常"].topLevelItemCount() == 1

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


def click_button(qt, window, text):
    qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    (control,) = [button for button in window.findChildren(QPushButton) if button.text() == text]
    assert control.isEnabled()
    control.click()


def test_selected_material_can_be_confirmed_without_separate_voucher_save(qt, tmp_path, monkeypatch):
    source = tmp_path / "shopping.pdf"
    write_pdf(source, 43338)
    store = Store(tmp_path / "app")
    window = ui.MainWindow(store, Path("unused"))
    warnings = []
    monkeypatch.setattr(window, "warn", warnings.append)
    try:
        window.show()
        assert window.welcome_start.isVisible()
        assert not window.workbench_page.isVisible()
        batch = store.create_batch("测试人", "测试组", "2026-11-10")
        window.reload_batches(batch.id)
        assert not window.welcome_start.isVisible()
        assert window.first_steps.isVisible()
        assert "先添加附件" in window.first_steps_title.text()
        item, _ = store.import_file(batch.id, "日常", source)
        store.update_attachment(item.id, recognition={
            "kind": "发票", "invoice_number": "12345678901234567890",
            "total_cents": 43338, "invoice_date": "2026-08-24",
        })
        window.refresh()
        assert window.first_steps.isVisible()
        assert "附件归入一个报销项目" in window.first_steps_title.text()
        lane = window.lanes["日常"]
        lane.setCurrentItem(lane.topLevelItem(0))
        window.activateWindow()
        qt.processEvents()
        assert window.new_expense_button.property("hasMaterials")
        click_button(qt, window, "新建报销项目")
        qt.processEvents()
        assert not window.first_steps.isVisible()
        assert window.expense_inputs[0].hasFocus()
        assert window.form_panel.property("creating") and window.entry_hint.isVisible()
        window.resize(940, 600)
        qt.processEvents()
        assert window.size().width() == 940 and window.size().height() == 600
        assert window.detail_tabs.geometry().bottom() < window.action_panel.geometry().top()
        window.resize(1180, 760)
        assert "待整理附件 1 份" in window.progress_label.text()
        assert not store.snapshot(batch.id).expenses
        click_button(qt, window, "取消新建")
        assert window.first_steps.isVisible()
        assert not window.form_panel.property("creating") and window.entry_hint.isHidden()
        assert window.expense_inputs is None
        assert window.current_attachment.id == item.id
        assert not store.snapshot(batch.id).expenses
        click_button(qt, window, "新建报销项目")
        title, day, amount = window.expense_inputs
        assert day.text() == "2026-08-24"
        source_note = next(label for label in window.project_scroll.findChildren(QLabel)
                           if label.accessibleName() == "发生日期来源")
        assert "发票开票日" in source_note.text()
        assert amount.text() == "433.38"
        title.setText("购物")
        day.setText("")
        click_button(qt, window, "确认并计入")
        assert len(warnings) == 1
        assert store.snapshot(batch.id).attachments[0].invoice_number == ""
        day.setText("2026-08-24")
        click_button(qt, window, "确认并计入")
        saved = store.snapshot(batch.id)
        assert not window.first_steps.isVisible()
        assert not window.form_panel.property("creating")
        assert saved.attachments[0].invoice_number == "12345678901234567890"
        assert saved.expenses[0].status == "included"
        assert "¥433.38" in window.summary.text()
        assert "待核对项目 0 笔" in window.progress_label.text()
    finally:
        window.close()
        store.close()


def test_join_existing_expense_updates_voucher_total_and_requires_confirmation(qt, tmp_path):
    original = tmp_path / "original.pdf"
    source = tmp_path / "extra.pdf"
    write_pdf(original, 23740)
    write_pdf(source, 27376)
    store = Store(tmp_path / "app")
    window = ui.MainWindow(store, Path("unused"))

    def accept_dialog():
        dialog = qt.activeModalWidget()
        assert isinstance(dialog, QDialog)
        dialog.accept()

    try:
        batch = store.create_batch("测试人", "测试组", "2026-11-10")
        first, _ = store.import_file(batch.id, "其他", original)
        expense = store.create_expense_with_vouchers(
            batch.id, "其他", {first.id: dict(kind="发票", amount_cents=23740, invoice_number="101")},
            title="出行", date="2026-08-21", amount_cents=23740, status="included", amount_mode="legacy",
        )
        item, _ = store.import_file(batch.id, "其他", source)
        store.update_attachment(item.id, recognition={"kind": "发票", "total_cents": 27376, "invoice_number": "102"})
        window.reload_batches(batch.id)
        lane = window.lanes["其他"]
        lane.setCurrentItem(lane.topLevelItem(1))
        QTimer.singleShot(0, accept_dialog)
        click_button(qt, window, "加入已有项目")
        assert all(voucher.expense_id == expense.id for voucher in store.snapshot(batch.id).attachments)
        assert store.snapshot(batch.id).expenses[0].status == "pending"
        assert window.current_attachment.id == item.id
        assert window.expense_inputs[2].text() == "511.16"
        click_button(qt, window, "确认并计入")
        assert "¥511.16" in window.summary.text()
    finally:
        window.close()
        store.close()


def test_choice_ignores_wheel_and_calendar_writes_iso_date(qt):
    chooser = ui.choices([("甲", 1), ("乙", 2)])
    wheel = QWheelEvent(QPointF(), QPointF(), QPoint(), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.ScrollUpdate, False)
    qt.sendEvent(chooser, wheel)
    assert chooser.currentData() == 1
    assert not wheel.isAccepted()

    field = ui.DateField("2026-08-21")
    field.show()
    try:
        field.calendar_button.click()
        assert field.calendar_dialog.isVisible()
        calendar = field.calendar_dialog.findChild(QCalendarWidget)
        assert calendar.selectedDate() == QDate(2026, 8, 21)
        calendar.clicked.emit(QDate(2026, 9, 12))
        assert field.text() == "2026-09-12"
        assert field.calendar_dialog is None
    finally:
        field.close()
        qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_project_and_attachment_views_keep_edits_and_allow_drag_detach(qt, tmp_path):
    store = Store(tmp_path / "app")
    window = ui.MainWindow(store, Path("unused"))
    try:
        batch = store.create_batch("测试人", "测试组", "2026-11-11")
        project = store.create_expense(batch.id, "日常", title="办公用品", date="2026-11-10", amount_cents=8000)
        attachments = []
        for name, cents in (("发票.pdf", 8000), ("订单.pdf", 4500)):
            source = tmp_path / name
            write_pdf(source, cents)
            attachment, _ = store.import_file(batch.id, "日常", source, project.id)
            attachments.append(attachment)
        store.update_attachment(attachments[1].id, recognition={"kind": "订单", "total_cents": 4500})
        window.reload_batches(batch.id)
        window.refresh(("expense", project.id))
        window.show()
        assert window.detail_tabs.currentWidget() is window.project_scroll
        window.expense_inputs[0].setText("办公用品采购")

        lane = window.lanes["日常"]
        parent = lane.topLevelItem(0)
        parent.setExpanded(True)
        lane.setCurrentItem(parent.child(1))
        assert window.detail_tabs.currentWidget() is window.attachment_scroll
        assert window.current_attachment.id == attachments[1].id
        assert window.detail_title.text() == "办公用品"
        qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        recognition = window.attachment_scroll.findChild(QWidget, "recognitionDetail")
        assert recognition.isHidden()
        click_button(qt, window, "展开识别明细")
        assert not recognition.isHidden()
        click_button(qt, window, "收起识别明细")
        assert recognition.isHidden()
        lane.setCurrentItem(parent)
        assert window.detail_tabs.currentWidget() is window.project_scroll
        assert window.expense_inputs[0].text() == "办公用品采购"

        # Older material-only projects remain editable, but are no longer a new-project action.
        store.update_expense(project.id, status="archived")
        window.refresh(("expense", project.id))
        click_button(qt, window, "保存材料项目")
        snapshot = store.snapshot(batch.id)
        assert snapshot.expenses[0].status == "archived"
        assert "仅附材料" in window.detail_status.text()
        plan = build_plan(snapshot)
        assert plan.total_cents == 0 and len(plan.files) == 2

        window.move_items("日常", [("attachment", attachments[1].id)], None)
        assert store.snapshot(batch.id).attachments[1].expense_id is None
        assert window.current_attachment.id == attachments[1].id
        assert not window.detail_tabs.isTabVisible(0)
        assert window.detail_tabs.currentWidget() is window.attachment_scroll
    finally:
        window.close()
        store.close()


def test_automatic_classification_fills_independent_fields_and_preserves_manual_edits(qt, tmp_path, monkeypatch):
    store = Store(tmp_path / "app")
    batch = store.create_batch("测试人", "测试组", "2026-11-11")
    source = tmp_path / "凭证.pdf"
    write_pdf(source, 220)
    item, _ = store.import_file(batch.id, "差旅", source)
    window = ui.MainWindow(store, Path("unused"))
    try:
        window.refresh(("attachment", item.id))
        window.show()
        qt.processEvents()
        kind = next(c for c in window.attachment_scroll.findChildren(QComboBox) if c.accessibleName() == "附件类型")
        amount = next(c for c in window.attachment_scroll.findChildren(QLineEdit) if c.accessibleName() == "附件金额")
        amount.setText("12.34")
        amount.textEdited.emit("12.34")
        monkeypatch.setattr(ui, "recognize", lambda *a, **k: {"kind": "发票", "total_cents": 9999})
        monkeypatch.setattr(window, "run_job", lambda action, success, failure, **k: success(action()))
        window.queue_ocr(item)
        assert kind.currentData() == "发票"
        assert amount.text() == "12.34"
        assert store.snapshot(batch.id).attachments[0].amount_cents is None

        kind.setCurrentIndex(kind.findData("订单"))
        kind.activated.emit(kind.currentIndex())
        amount.clear()
        amount.textEdited.emit("")
        window.queue_ocr(item)
        assert kind.currentData() == "订单" and amount.text() == ""
        cached = window.capture_voucher()
        assert window.voucher_draft(store.snapshot(batch.id).attachments[0], cached)["amount"] == ""

        # A previously saved amount must not suppress automatic selection of a blank type.
        saved = store.update_attachment(item.id, amount_cents=6789)
        draft = window.voucher_draft(saved)
        assert draft["kind"] == "发票" and draft["amount"] == "67.89"
    finally:
        window.close()
        store.close()


def test_batch_recognition_keeps_confirmed_values_and_membership(qt, tmp_path, monkeypatch):
    store = Store(tmp_path / "app")
    batch = store.create_batch("测试人", "测试组", "2026-11-11")
    items = []
    for name, cents in (("凭证一.pdf", 1200), ("凭证二.pdf", 2300)):
        source = tmp_path / name
        write_pdf(source, cents)
        item, _ = store.import_file(batch.id, "日常", source)
        items.append(item)
    project = store.create_expense_with_vouchers(
        batch.id, "日常", {a.id: dict(kind="发票", amount_cents=1000) for a in items},
        title="采购", date="2026-11-11", amount_cents=2000, status="included",
    )
    window = ui.MainWindow(store, Path("unused"))
    calls = []
    def recognized(path, *a, **k):
        calls.append(path)
        return {"kind": "订单", "total_cents": 99999}
    monkeypatch.setattr(ui, "recognize", recognized)
    monkeypatch.setattr(window, "run_job", lambda action, success, failure, **k: success(action()))
    try:
        window.recognize_batch()
        snapshot = store.snapshot(batch.id)
        assert len(calls) == 2
        assert snapshot.expenses == (project,)
        assert all(a.kind == "发票" and a.amount_cents == 1000 and a.expense_id == project.id for a in snapshot.attachments)
        assert all(a.recognition["kind"] == "订单" for a in snapshot.attachments)
    finally:
        window.close()
        store.close()

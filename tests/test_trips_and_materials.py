from contextlib import closing
from pathlib import Path
import sqlite3

import pytest
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QComboBox, QLabel, QLineEdit, QPushButton

from reimbursement import ui
from reimbursement.exporter import build_plan
from reimbursement.models import voucher_total_cents
from reimbursement.smoke import write_pdf
from reimbursement.store import Store


@pytest.fixture
def workspace(qt, tmp_path, monkeypatch):
    store = Store(tmp_path / "app")
    batch = store.create_batch("测试人", "测试单位", "2026-11-11")
    trip = store.create_trip(batch.id, "会议", "2026-11-01", "2026-11-02")
    other = store.create_trip(batch.id, "调研", "2026-11-05", "2026-11-06")
    source = tmp_path / "发票.pdf"
    write_pdf(source, 200)
    attachment, _ = store.import_file(batch.id, "差旅", source)
    expense = store.create_expense_with_vouchers(
        batch.id, "差旅", {attachment.id: dict(kind="发票", amount_cents=68000)},
        title="会议住宿", date="2026-11-03", trip_id=trip.id, amount_mode="vouchers", status="included",
    )
    window = ui.MainWindow(store, Path("unused"))
    monkeypatch.setattr(window, "warn", lambda message: pytest.fail(str(message)))
    window.refresh(("expense", expense.id))
    window.show()
    qt.processEvents()
    try:
        yield window, store, batch, trip, other, expense, attachment
    finally:
        window.close()
        store.close()


def test_edit_trip_from_project_preserves_identity_drafts_and_fixes_date_warning(qt, workspace):
    window, store, batch, trip, other, expense, attachment = workspace
    assert any("超出行程" in issue.message for issue in build_plan(store.snapshot(batch.id)).issues)
    assert window.trip_list.topLevelItemCount() == 2
    assert window.trip_list.topLevelItem(0).text(3) == "¥680.00"
    window.expense_inputs[0].setText("尚未保存的住宿名称")
    window.expense_inputs[2].setText("660.00")
    card = window.project_scroll.findChild(ui.QFrame, "tripCard")
    edit_button = next(b for b in card.findChildren(QPushButton) if b.text() == "编辑")
    dialogs = []

    def edit_dialog():
        dialog = qt.activeModalWidget()
        dialogs.append(dialog.windowTitle())
        dialog.findChildren(QLineEdit)[0].setText("学术会议")
        fields = dialog.findChildren(ui.DateField)
        fields[1].setText("2026-11-04")
        dialog.accept()

    QTimer.singleShot(0, edit_dialog)
    edit_button.click()
    assert dialogs == ["编辑行程"]
    snapshot = store.snapshot(batch.id)
    assert len(snapshot.trips) == 2
    changed = next(t for t in snapshot.trips if t.id == trip.id)
    assert (changed.name, changed.end_date) == ("学术会议", "2026-11-04")
    assert snapshot.expenses[0].trip_id == trip.id
    assert snapshot.expenses[0].amount_cents == 68000
    assert snapshot.attachments[0].expense_id == expense.id
    assert window.expense_inputs[0].text() == "尚未保存的住宿名称"
    assert window.expense_inputs[2].text() == "660.00"
    assert card.findChild(QComboBox).currentText() == "学术会议"
    assert not any("超出行程" in label.text() for label in card.findChildren(QLabel))
    assert not any("超出行程" in issue.message for issue in build_plan(snapshot).issues)


def test_overview_edits_selected_trip_not_another_trip(qt, workspace):
    window, store, batch, trip, other, expense, attachment = workspace
    window.trip_list.setCurrentItem(window.trip_list.topLevelItem(1))

    def edit_dialog():
        dialog = qt.activeModalWidget()
        assert dialog.findChildren(QLineEdit)[0].text() == "调研"
        dialog.findChildren(ui.DateField)[1].setText("2026-11-08")
        dialog.accept()

    QTimer.singleShot(0, edit_dialog)
    window.edit_overview_trip_button.click()
    snapshot = store.snapshot(batch.id)
    assert snapshot.trips[0] == trip
    assert snapshot.trips[1].end_date == "2026-11-08"
    assert window.expense_inputs[0].text() == "会议住宿"


def test_actions_belong_to_form_above_preview_and_new_projects_have_no_archive_button(qt, workspace):
    window, store, batch, trip, other, expense, attachment = workspace
    window.resize(940, 600)
    qt.processEvents()
    buttons = [b for b in window.action_panel.findChildren(QPushButton) if b.text() in ("保存待核对", "确认并计入")]
    assert len(buttons) == 2
    preview_y = window.preview_panel.mapTo(window, QPoint()).y()
    assert all(b.mapTo(window, b.rect().bottomLeft()).y() < preview_y for b in buttons)
    assert window.width() == 940 and window.height() == 600
    assert not any(b.text() == "仅附材料，不计金额" for b in window.findChildren(QPushButton))


def test_supporting_role_changes_total_without_dropping_attachment(qt, workspace):
    window, store, batch, trip, other, expense, first = workspace
    source = store.root / "额外订单.pdf"
    write_pdf(source, 310)
    order, _ = store.import_file(batch.id, "差旅", source, expense.id)
    store.update_attachment(order.id, kind="订单", amount_cents=50000)
    window.refresh(("attachment", first.id))
    qt.processEvents()
    role = next(c for c in window.attachment_scroll.findChildren(QComboBox)
                if c.accessibleName() == "附件用途" and c.isVisibleTo(window))
    role.setCurrentIndex(role.findData("supporting"))
    assert window.expense_inputs[2].text() == "500.00"
    next(b for b in window.action_panel.findChildren(QPushButton)
         if b.text() == "确认并计入" and b.isVisibleTo(window)).click()
    snapshot = store.snapshot(batch.id)
    assert snapshot.expenses[0].amount_cents == 50000
    assert snapshot.expenses[0].status == "included"
    assert len(snapshot.attachments) == 2
    assert snapshot.attachments[0].amount_role == "supporting"
    assert len(build_plan(snapshot).files) == 2


def test_order_payment_invoice_priority_and_explicit_supplements():
    invoice = dict(kind="发票", amount_cents=10000)
    order = dict(kind="订单", amount_cents=9000)
    payment = dict(kind="支付记录", amount_cents=9000)
    assert voucher_total_cents([order, payment]) == 9000
    assert voucher_total_cents([invoice, order, payment]) == 10000
    assert voucher_total_cents([invoice, {**order, "amount_role": "supporting"}]) == 10000
    assert voucher_total_cents([{**invoice, "amount_role": "supporting"}, order, payment]) == 9000
    assert voucher_total_cents([{**payment, "amount_role": "supporting"}]) is None
    assert voucher_total_cents([order, {"kind": "订单", "amount_cents": None}]) is None


def test_multiple_trips_export_independent_totals_and_unpriced_trip_materials(workspace):
    window, store, batch, trip, other, expense, first = workspace
    source = store.root / "调研车票.pdf"
    write_pdf(source, 320)
    ticket, _ = store.import_file(batch.id, "差旅", source)
    second = store.create_expense_with_vouchers(
        batch.id, "差旅", {ticket.id: dict(kind="车票", amount_cents=1200)},
        title="调研交通", date="2026-11-05", trip_id=other.id, amount_mode="vouchers", status="included",
    )
    source = store.root / "出差审批.pdf"
    write_pdf(source, 330)
    approval, _ = store.import_file(batch.id, "差旅", source)
    store.update_attachment(approval.id, trip_id=other.id, kind="说明", amount_cents=900000)
    window.refresh()
    plan = build_plan(store.snapshot(batch.id))
    assert not plan.errors
    assert plan.total_cents == 69200
    assert {id: cents for id, _, cents in plan.trip_totals} == {trip.id: 68000, other.id: 1200}
    assert len(plan.files) == 3
    assert next(f for f in plan.files if f.attachments[0].id == approval.id).expense_id is None
    assert window.trip_list.topLevelItem(1).text(3) == "¥12.00"


def test_v2_migration_preserves_confirmed_totals_and_files(tmp_path):
    root = tmp_path / "v2-ledger"
    with closing(Store(root)) as store:
        batch = store.create_batch("成员", "课题组", "2026-11-11")
        source = tmp_path / "订单.pdf"
        source.write_bytes(b"original order")
        attachment, _ = store.import_file(batch.id, "日常", source)
        expense = store.create_expense_with_vouchers(batch.id, "日常", {attachment.id: dict(kind="订单", amount_cents=1200)},
                                                      title="采购", date="2026-11-11", amount_mode="vouchers", status="included")
    with closing(sqlite3.connect(root / "ledger.sqlite3")) as database:
        database.execute("ALTER TABLE attachments DROP COLUMN amount_role")
        database.execute("PRAGMA user_version = 2")
    with closing(Store(root)) as restored:
        snapshot = restored.snapshot(batch.id)
        assert snapshot.expenses[0] == expense
        assert snapshot.attachments[0].amount_role == "auto"
        assert snapshot.attachments[0].path.read_bytes() == b"original order"
        assert source.read_bytes() == b"original order"
        with pytest.raises(ValueError, match="补充材料"):
            restored.update_attachment(attachment.id, amount_role="invalid")
        assert restored.snapshot(batch.id) == snapshot

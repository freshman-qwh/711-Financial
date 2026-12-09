from contextlib import closing
from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog, QFileDialog, QLabel, QListWidget, QPushButton

from reimbursement import ui
from reimbursement.smoke import write_pdf
from reimbursement.store import Store


@pytest.fixture
def workspace(qt, tmp_path):
    with closing(Store(tmp_path / "app")) as store:
        batch = store.create_batch("测试人", "测试组", "2026-11-10")
        window = ui.MainWindow(store, Path("unused"))
        try:
            window.reload_batches(batch.id)
            yield window, store, batch.id
        finally:
            window.close()


def project(store, batch_id, title, category="日常", **values):
    fields = {"date": "2026-11-09", "amount_cents": 1200, **values}
    return store.create_expense(batch_id, category, title=title, **fields)


def invoice(store, batch_id, expense, root, name, cents, *, number=""):
    file = root / name
    write_pdf(file, cents)
    item, _ = store.import_file(batch_id, expense.category, file, expense.id)
    return store.update_attachment(item.id, kind="发票", invoice_number=number, amount_cents=cents)


def confirm(window):
    control = next(button for button in window.action_panel.findChildren(QPushButton)
                   if button.text() == "确认并计入" and button.isVisibleTo(window))
    control.click()


def select_projects(window, active, *others):
    window.refresh(("expense", active.id))
    lane = window.lanes[active.category]
    ids = {item.id for item in others}
    for index in range(lane.topLevelItemCount()):
        row = lane.topLevelItem(index)
        kind, item_id = row.data(0, ui.KEY)
        if kind == "expense" and item_id in ids:
            row.setSelected(True)


def inspect_batch_report(monkeypatch):
    seen = []

    def accept(dialog):
        assert dialog.windowTitle() == "批量确认结果"
        summary = dialog.findChild(QLabel).text()
        reasons = dialog.findChild(QListWidget)
        seen.append((summary, [reasons.item(index).text() for index in range(reasons.count())]))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", accept)
    return seen


def test_confirmation_advances_in_filtered_board_order_and_wraps(workspace):
    window, store, batch_id = workspace
    trip = store.create_trip(batch_id, "测试出差", "2026-11-08", "2026-11-10")
    first = project(store, batch_id, "核对组差旅", "差旅", trip_id=trip.id)
    current = project(store, batch_id, "核对组日常")
    hidden = project(store, batch_id, "另一份材料")
    last = project(store, batch_id, "核对组其他", "其他")
    window.refresh(("expense", current.id))
    window.search.setText("核对组")
    window.status_filter.setCurrentIndex(window.status_filter.findData("pending"))

    confirm(window)

    assert window.selected_keys() == [("expense", last.id)]
    assert "已确认「核对组日常」" in window.statusBar().currentMessage()
    assert "剩余 2 笔" in window.statusBar().currentMessage()
    confirm(window)
    assert window.selected_keys() == [("expense", first.id)]
    assert "剩余 1 笔" in window.statusBar().currentMessage()
    confirm(window)
    assert window.search.text() == "核对组" and window.status_filter.currentData() == "pending"
    assert "当前视图的待核对项目已全部确认" in window.statusBar().currentMessage()
    assert [item.id for item in store.snapshot(batch_id).expenses if item.status == "pending"] == [hidden.id]

    window.clear_filters()
    window.refresh(("expense", hidden.id))
    confirm(window)
    assert window.statusBar().currentMessage() == "待核对项目已全部确认，可点击「预览并导出」。"


def test_resaving_an_included_expense_keeps_its_selection(workspace):
    window, store, batch_id = workspace
    included = project(store, batch_id, "已审核", status="included")
    pending = project(store, batch_id, "等待审核")
    window.refresh(("expense", included.id))
    window.expense_inputs[0].setText("已审核的名称修订")

    confirm(window)

    assert window.selected_keys() == [("expense", included.id)]
    first, second = store.snapshot(batch_id).expenses
    assert (first.title, first.status, second.id, second.status) == ("已审核的名称修订", "included", pending.id, "pending")


def test_batch_confirms_valid_projects_and_lists_each_skip_reason(workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    good = project(store, batch_id, "可确认")
    unnamed = project(store, batch_id, "")
    undated = project(store, batch_id, "缺日期", date="")
    unpriced = project(store, batch_id, "缺金额", amount_cents=None)
    conflicting = project(store, batch_id, "同号金额冲突")
    invoice(store, batch_id, conflicting, tmp_path, "同号票甲.pdf", 3001, number="１２ ３４")
    invoice(store, batch_id, conflicting, tmp_path, "同号票乙.pdf", 3002, number="1234")
    waiting = project(store, batch_id, "还有识别任务")
    ocr_item = invoice(store, batch_id, waiting, tmp_path, "识别中的票.pdf", 3003)
    window.ocr_jobs[ocr_item.id] = object()
    legacy = project(store, batch_id, "旧申报差异", amount_mode="legacy")
    invoice(store, batch_id, legacy, tmp_path, "旧申报的票.pdf", 3004)
    active = project(store, batch_id, "原名称", date="")
    included = project(store, batch_id, "已计入的所选项", status="included")
    untouched = project(store, batch_id, "未选中的待核对")

    warnings = []
    monkeypatch.setattr(window, "warn", lambda error: warnings.append(str(error)))
    window.refresh(("expense", waiting.id))
    confirm(window)
    assert "附件仍在识别中" in warnings[-1] and ocr_item.original_name in warnings[-1]
    window.refresh(("expense", conflicting.id))
    confirm(window)
    assert "1234 对应的附件金额不一致" in warnings[-1]

    select_projects(window, active, good, unnamed, undated, unpriced, conflicting, waiting, legacy, included)
    title, day, _ = window.expense_inputs
    title.setText("当前编辑的项目")
    day.setText("2026-11-08")
    seen = inspect_batch_report(monkeypatch)
    assert window.batch_confirm_button.isEnabled()
    window.batch_confirm_button.click()

    assert len(seen) == 1 and seen[0][0] == "已确认并计入 2 笔，跳过 6 笔。"
    reasons = seen[0][1]
    for title_text, expected in (
        ("未命名项目", "请填写项目名称"), ("缺日期", "请填写发生日期"), ("缺金额", "请填写申报金额"),
        ("同号金额冲突", warnings[1]), ("还有识别任务", warnings[0]), ("旧申报差异", "申报金额与附件合计不一致"),
    ):
        assert any(f"「{title_text}」" in reason and expected in reason for reason in reasons)
    saved = {item.id: item for item in store.snapshot(batch_id).expenses}
    assert {item_id for item_id, item in saved.items() if item.status == "included"} == {good.id, active.id, included.id}
    assert saved[untouched.id].status == "pending"
    assert (saved[active.id].title, saved[active.id].date) == ("当前编辑的项目", "2026-11-08")


def test_batch_checks_required_trip_and_preserves_failed_active_editor(workspace, monkeypatch):
    window, store, batch_id = workspace
    trip = store.create_trip(batch_id, "测试出差", "2026-11-08", "2026-11-10")
    good = project(store, batch_id, "行程已指定", "差旅", trip_id=trip.id)
    blocked = project(store, batch_id, "行程待指定", "差旅")
    select_projects(window, blocked, good)
    window.expense_inputs[0].setText("正在修改的标题")
    seen = inspect_batch_report(monkeypatch)

    window.batch_confirm_button.click()

    assert seen[0][0] == "已确认并计入 1 笔，跳过 1 笔。"
    assert "选择或新建行程" in seen[0][1][0]
    assert window.expense_inputs[0].text() == "正在修改的标题"
    saved = store.snapshot(batch_id).expenses
    assert [(item.title, item.status) for item in saved] == [(good.title, "included"), (blocked.title, "pending")]


@pytest.mark.parametrize("as_zip", [False, True])
def test_successful_export_passes_the_finished_output_to_location_dialog(workspace, tmp_path, monkeypatch, as_zip):
    window, store, batch_id = workspace
    expense = project(store, batch_id, "合成附件")
    invoice(store, batch_id, expense, tmp_path, "测试发票.pdf", 1200)
    store.update_expense(expense.id, status="included")
    destination = tmp_path / "移动前的审核目录"
    destination.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(destination))
    seen = []
    monkeypatch.setattr(ui, "show_export_completed", lambda parent, output, *, as_zip: seen.append((parent, output, as_zip)))

    def export(dialog):
        assert dialog.windowTitle() == "导出预览"
        text = "导出压缩包" if as_zip else "导出文件夹"
        control = next(button for button in dialog.findChildren(QPushButton) if button.text() == text)
        assert control.isEnabled()
        control.click()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", export)
    window.open_export()

    (parent, output, actual_zip), = seen
    assert parent is window and actual_zip == as_zip and output.parent == destination
    assert (output.is_file() and output.suffix == ".zip") if as_zip else (output / "报销汇总.xlsx").is_file()

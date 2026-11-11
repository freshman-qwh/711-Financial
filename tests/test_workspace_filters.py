from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from reimbursement.store import Store
from reimbursement.smoke import write_pdf
from reimbursement.ui import MainWindow


@pytest.fixture
def workspace(qt, tmp_path):
    store = Store(tmp_path / "app")
    batch = store.create_batch("测试人", "测试组", "2026-11-11")
    project = store.create_expense(batch.id, "日常", title="耗材采购", date="2026-11-10",
                                   amount_cents=1200, status="included")
    source = tmp_path / "采购发票.pdf"
    write_pdf(source, 1200)
    attachment, _ = store.import_file(batch.id, "日常", source, project.id)
    store.update_expense(project.id, status="included")
    pending = store.create_expense(batch.id, "其他", title="快递", notes="补充说明")
    window = MainWindow(store, Path("unused"))
    window.show()
    try:
        yield window, store, batch, project, attachment, pending
    finally:
        window.close()
        store.close()


def test_search_finds_parent_by_filename_without_losing_edits_or_changing_total(workspace):
    window, store, batch, project, attachment, pending = workspace
    window.refresh(("expense", project.id))
    window.expense_inputs[0].setText("采购草稿")
    before = store.snapshot(batch.id)
    window.search.setText("采购发票.PDF")
    parent = window.lanes["日常"].topLevelItem(0)
    assert not parent.isHidden() and parent.isExpanded()
    assert window.lanes["其他"].topLevelItem(0).isHidden()
    assert window.expense_inputs[0].text() == "采购草稿"
    assert window.summary.text() == "¥12.00"
    assert store.snapshot(batch.id) == before


def test_hidden_selection_cannot_be_deleted_or_used_for_grouping(workspace):
    window, store, batch, project, attachment, pending = workspace
    window.refresh(("attachment", attachment.id))
    assert window.selected_keys()
    window.status_filter.setCurrentIndex(window.status_filter.findData("pending"))
    assert not window.selected_keys()
    assert not window.delete_button.isEnabled()
    assert not window.join_expense_button.isEnabled()
    assert window.lanes["日常"].topLevelItem(0).isHidden()
    assert not window.lanes["其他"].topLevelItem(0).isHidden()
    window.clear_filters()
    assert not window.lanes["日常"].topLevelItem(0).isHidden()
    assert window.summary.text() == "¥12.00"


def test_empty_results_and_export_issue_navigation_clear_filters(workspace):
    window, store, batch, project, attachment, pending = workspace
    window.search.setText("没有这份材料")
    assert all("没有匹配" in lane.empty_label.text() for lane in window.lanes.values())
    window.locate_export_issue(("expense", project.id))
    assert not window.search.text()
    assert not window.lanes["日常"].topLevelItem(0).isHidden()
    assert window.selected_keys() == [("expense", project.id)]


def test_new_batch_and_startup_choose_a_real_batch(qt, workspace):
    window, store, batch, project, attachment, pending = workspace
    assert window.batch_id == batch.id
    window.search.setText("补充说明")
    assert not window.lanes["其他"].topLevelItem(0).isHidden()
    second = store.create_batch("另一人", "测试组", "2026-11-12")
    window.reload_batches(second.id)
    assert not window.search.text()
    assert window.status_filter.currentData() == "all"
    assert not window.export_button.isEnabled()
    assert "添加附件" in window.lanes["日常"].empty_label.text()
    window.activateWindow()
    qt.processEvents()
    QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    qt.processEvents()
    assert window.search.hasFocus()


def test_compact_window_keeps_actions_and_amount_accessible(qt, workspace):
    window, store, batch, project, attachment, pending = workspace
    window.refresh(("expense", project.id))
    window.resize(940, 600)
    qt.processEvents()
    assert window.width() == 940 and window.height() == 600
    assert window.detail_tabs.height() >= 150
    assert window.detail_tabs.geometry().bottom() < window.action_panel.geometry().top()
    assert window.expense_inputs[2].isVisibleTo(window)
    assert window.details_split.sizes()[1] > 0
    assert window.export_button.isVisibleTo(window)

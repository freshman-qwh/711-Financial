from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QListWidget, QPushButton

from reimbursement.grouping import GroupingResult, GroupSuggestion
from reimbursement.grouping_dialog import GroupingDialog
from reimbursement.models import Attachment, Trip


def attachment(id_, filename, kind, category="差旅"):
    return Attachment(id_, 1, category, None, filename, str(id_), Path(filename), kind, 8320, "", None)


def suggestion(title, items, *, warnings=()):
    return GroupSuggestion(
        title=title, date="2026-08-04", date_source="来自行程单乘车日", amount_cents=8320,
        kind="打车", category=items[0].category, attachments=items,
        reason="同金额 ¥83.20，发票与行程单配对", warnings=warnings,
    )


@pytest.fixture
def dialog_data():
    paired = suggestion("会场打车", (attachment(1, "专票.pdf", "发票"), attachment(2, "明细.pdf", "行程单")))
    duplicate = suggestion("散页发票", (attachment(3, "重复散页.pdf", "发票"),),
                           warnings=("疑似与已有合并件重复",))
    collision = suggestion("同额发票", (attachment(4, "同额发票.pdf", "发票"),),
                           warnings=("同金额 ¥83.20 有多笔候选，请人工核对配对",))
    leftovers = (attachment(5, "辅助.pdf", "支付记录"), attachment(6, "散页.pdf", "行程单"))
    result = GroupingResult(scanned_count=6, suggestions=(paired, duplicate, collision), ungrouped=leftovers,
                            ungrouped_warnings={6: "疑似与已有合并件重复"})
    trips = (Trip(101, 1, "外地会议", "2026-08-03", "2026-08-05"),)
    return result, trips


def test_grouping_dialog_displays_proposals_warnings_and_ungrouped_files(qt, dialog_data):
    result, trips = dialog_data
    dialog = GroupingDialog(result, trips)
    try:
        summary = dialog.summary.text()
        assert all(part in summary for part in ("6 份待整理附件", "3 笔建议", "2 笔有歧义", "2 份附件待手动归属"))
        assert dialog.selected_suggestions() == (result.suggestions[0],)
        paired, duplicate, collision = (dialog.projects.topLevelItem(index) for index in range(3))
        assert [paired.text(index) for index in range(4)] == ["会场打车", "2026-08-04", "¥83.20", "差旅"]
        assert "专票.pdf（发票）" in paired.text(4)
        assert "明细.pdf（行程单）" in paired.text(4)
        assert "来自行程单乘车日" in dialog.details.toPlainText()
        assert "专票.pdf（发票）" in dialog.details.toPlainText()
        assert paired.checkState(0) == Qt.CheckState.Checked
        assert duplicate.checkState(0) == collision.checkState(0) == Qt.CheckState.Unchecked
        assert "疑似与已有合并件重复" in duplicate.text(5)
        assert duplicate.background(0).color().name() == "#fff0cf"
        dialog.projects.setCurrentItem(collision)
        assert "请人工核对配对" in dialog.details.toPlainText()

        dialog.tabs.setCurrentIndex(1)
        files = dialog.tabs.currentWidget().findChild(QListWidget)
        assert "辅助.pdf（支付记录）" in files.item(0).text()
        assert "散页.pdf（行程单）" in files.item(1).text()
        assert "疑似与已有合并件重复" in files.item(1).text()
    finally:
        dialog.close()


def test_grouping_dialog_bulk_selection_keyboard_and_default_trip(qt, dialog_data):
    result, trips = dialog_data
    dialog = GroupingDialog(result, trips)
    try:
        assert dialog.selected_trip_id() is None
        assert dialog.trip_combo.currentText() == "暂不指定"
        dialog.trip_combo.setCurrentIndex(dialog.trip_combo.findData(trips[0].id))
        assert dialog.selected_trip_id() == trips[0].id

        dialog.show()
        row = dialog.projects.topLevelItem(1)
        dialog.projects.setCurrentItem(row)
        QTest.keyClick(dialog.projects, Qt.Key.Key_Space)
        assert dialog.selected_suggestions() == result.suggestions[:2]
        assert dialog.selection_status.text() == "已选 2 笔"
        dialog.safe_select.click()
        assert dialog.selected_suggestions() == result.suggestions[:1]
        assert row.checkState(0) == Qt.CheckState.Unchecked
        dialog.clear_selection.click()
        assert not dialog.selected_suggestions()
        assert not dialog.generate_button.isEnabled()
        dialog.safe_select.click()
        assert dialog.generate_button.isEnabled()
        dialog.generate_button.click()
        assert dialog.result() == QDialog.DialogCode.Accepted
    finally:
        dialog.close()


def test_grouping_dialog_only_shows_trip_selector_for_travel_when_trips_exist(qt, dialog_data):
    result, trips = dialog_data
    day_item = attachment(1, "日常发票.pdf", "发票", "日常")
    daily = GroupingResult(scanned_count=1, suggestions=(suggestion("日常打车", (day_item,)),),
                           ungrouped=(), ungrouped_warnings={})
    for current, available in ((result, ()), (daily, trips)):
        dialog = GroupingDialog(current, available)
        try:
            assert dialog.trip_combo is None
            assert dialog.selected_trip_id() is None
        finally:
            dialog.close()


def test_grouping_dialog_no_proposals_opens_the_ungrouped_list_and_allows_cancel(qt):
    item = attachment(1, "孤立支付.png", "支付记录", "日常")
    result = GroupingResult(scanned_count=1, suggestions=(), ungrouped=(item,), ungrouped_warnings={})
    dialog = GroupingDialog(result, ())
    try:
        assert "待手动归属" in dialog.tabs.tabText(dialog.tabs.currentIndex())
        assert "孤立支付.png" in dialog.tabs.currentWidget().findChild(QListWidget).item(0).text()
        assert not dialog.generate_button.isEnabled()
        assert not dialog.safe_select.isEnabled()
        assert dialog.remove_duplicates.parentWidget().isHidden()
        cancel = next(button for button in dialog.findChildren(QPushButton) if button.text() == "取消")
        cancel.click()
        assert dialog.result() == QDialog.DialogCode.Rejected
    finally:
        dialog.close()


def test_duplicate_cleanup_is_opt_in_and_only_uses_unselected_explicit_duplicate_ids(qt, dialog_data):
    result, trips = dialog_data
    other = attachment(7, "普通订单.pdf", "订单")
    mixed = replace(result.suggestions[1], attachments=(*result.suggestions[1].attachments, other),
                    warnings=("附件日期需复核",))
    result = replace(result, scanned_count=7, suggestions=(result.suggestions[0], mixed, result.suggestions[2]),
                     duplicate_attachment_ids=frozenset({3, 6, 999}))
    dialog = GroupingDialog(result, trips)
    try:
        assert dialog.remove_duplicates.text() == "同时从当前批次移除未勾选的重复散页（保留原始文件）"
        assert dialog.remove_duplicates.isEnabled()
        assert not dialog.remove_duplicates.isChecked()
        assert "2 份重复散页工作副本" in dialog.cleanup_note.text()
        assert "保留磁盘原件" in dialog.cleanup_note.text()
        assert "导出预检" in dialog.cleanup_note.text()
        assert dialog.duplicate_attachment_ids_to_remove() == frozenset()

        dialog.remove_duplicates.click()
        assert dialog.duplicate_attachment_ids_to_remove() == frozenset({3, 6})
        assert dialog.generate_button.text() == "生成所选项目"

        dialog.projects.topLevelItem(1).setCheckState(0, Qt.CheckState.Checked)
        assert "1 份重复散页工作副本" in dialog.cleanup_note.text()
        assert dialog.duplicate_attachment_ids_to_remove() == frozenset({6})

        dialog.clear_selection.click()
        assert dialog.selected_suggestions() == ()
        assert dialog.duplicate_attachment_ids_to_remove() == frozenset({3, 6})
        assert dialog.generate_button.text() == "移除重复散页"
        assert dialog.generate_button.isEnabled()
    finally:
        dialog.close()
        dialog.deleteLater()
        qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_duplicate_cleanup_can_be_confirmed_on_its_own_for_ungrouped_scatter(qt):
    item = attachment(1, "重复行程单.pdf", "行程单")
    result = GroupingResult(scanned_count=1, suggestions=(), ungrouped=(item,),
                            ungrouped_warnings={1: "疑似与已有合并件重复"}, duplicate_attachment_ids=frozenset({1}))
    dialog = GroupingDialog(result, ())
    try:
        assert dialog.remove_duplicates.isEnabled()
        assert not dialog.generate_button.isEnabled()
        dialog.remove_duplicates.click()
        assert dialog.generate_button.text() == "移除重复散页"
        assert dialog.generate_button.isEnabled()
        assert dialog.duplicate_attachment_ids_to_remove() == frozenset({1})

        dialog.generate_button.click()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog.selected_suggestions() == ()
    finally:
        dialog.close()
        dialog.deleteLater()
        qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)

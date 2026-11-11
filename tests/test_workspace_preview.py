from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest

from reimbursement import ui
from reimbursement.smoke import write_pdf
from reimbursement.store import Store


@pytest.fixture
def workspace(qt, tmp_path):
    store = Store(tmp_path / "app")
    batch = store.create_batch("测试人", "测试组", "2026-11-10")
    window = ui.MainWindow(store, Path("unused"))
    window.show()
    try:
        yield window, store, batch.id
    finally:
        window.close()
        store.close()


@pytest.mark.parametrize("suffix", [".pdf", ".png"])
def test_preview_zoom_scroll_and_popup_restore(qt, workspace, tmp_path, suffix):
    window, store, batch_id = workspace
    source = tmp_path / f"凭证{suffix}"
    if suffix == ".pdf":
        write_pdf(source, 620)
    else:
        Image.new("RGB", (2400, 1050), "white").save(source)
    attachment, _ = store.import_file(batch_id, "日常", source)
    window.refresh(("attachment", attachment.id))
    assert window.pool.waitForDone(5000)
    qt.processEvents()

    initial_ratio = window.preview.zoom_ratio()
    assert 0 < initial_ratio < 1
    window.zoom_in.click()
    assert window.preview.zoom_ratio() > initial_ratio
    window.zoom_out.click()
    assert window.preview.zoom_ratio() == pytest.approx(initial_ratio, abs=0.002)
    window.zoom_actual.click()
    qt.processEvents()
    assert window.zoom_label.text() == "100%"
    assert window.preview.horizontalScrollBar().maximum() > 0
    window.zoom_in.click()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    assert window.preview.pixmap.width() > window.preview.base_width
    assert window.zoom_label.text() == "125%"
    window.zoom_fit.click()
    assert window.preview.zoom_ratio() == initial_ratio

    QTest.mouseDClick(window.preview.image, Qt.MouseButton.LeftButton)
    dialog = window.preview_dialog
    assert dialog.windowTitle() == f"查看附件 · {source.name}"
    assert dialog.isVisible()
    assert window.preview_panel.parentWidget() is dialog
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert window.preview_dialog is None
    assert window.details_split.widget(1) is window.preview_panel
    assert window.preview_panel.isVisible()
    assert window.preview_expand.text() == "放大查看"
    window.preview_expand.click()
    assert window.preview_dialog is not None
    QTest.mouseDClick(window.preview.image, Qt.MouseButton.LeftButton)
    assert window.preview_dialog is None
    window.preview.message("没有预览")
    QTest.mouseDClick(window.preview.image, Qt.MouseButton.LeftButton)
    assert window.preview_dialog is None


def test_same_lane_drop_preserves_trip_and_cross_lane_clears_it(workspace, tmp_path):
    window, store, batch_id = workspace
    source = tmp_path / "行程单.pdf"
    write_pdf(source, 240)
    trip = store.create_trip(batch_id, "市内出行", "2026-11-01", "2026-11-03")
    attachment, _ = store.import_file(batch_id, "差旅", source)
    store.update_attachment(attachment.id, trip_id=trip.id)
    key = ("attachment", attachment.id)
    window.refresh(key)

    window.move_items("差旅", [key], None)
    assert store.snapshot(batch_id).attachments[0].trip_id == trip.id
    window.move_items("其他", [key], None)
    (moved,) = store.snapshot(batch_id).attachments
    assert (moved.category, moved.trip_id) == ("其他", None)


def test_remove_dialog_names_target_and_preserves_files(qt, workspace, tmp_path):
    window, store, batch_id = workspace
    source = tmp_path / "购物.pdf"
    write_pdf(source, 220)
    original = source.read_bytes()
    expense = store.create_expense(batch_id, "日常", title="耗材采购")
    attachment, _ = store.import_file(batch_id, "日常", source, expense.id)
    window.refresh(("expense", expense.id))
    dialogs = []

    def answer(key):
        dialog = qt.activeModalWidget()
        dialogs.append((dialog.windowTitle(), dialog.text(), dialog.defaultButton().text()))
        QTest.keyClick(dialog, key)

    QTimer.singleShot(0, lambda: answer(Qt.Key.Key_Return))
    QTest.keyClick(window.lanes["日常"], Qt.Key.Key_Delete)
    assert dialogs[0][0] == "删除项目"
    assert "耗材采购" in dialogs[0][1] and "保留 1 份附件" in dialogs[0][1]
    assert dialogs[0][2] == "删除项目"
    snapshot = store.snapshot(batch_id)
    assert not snapshot.expenses
    assert snapshot.attachments[0].expense_id is None

    key = ("attachment", attachment.id)
    QTimer.singleShot(0, lambda: answer(Qt.Key.Key_Escape))
    window.remove_records([key])
    assert dialogs[1][0] == "删除附件"
    assert "购物.pdf" in dialogs[1][1] and "源文件" not in dialogs[1][1]
    assert store.snapshot(batch_id).attachments
    QTimer.singleShot(0, lambda: answer(Qt.Key.Key_Return))
    window.remove_records([key])
    assert not store.snapshot(batch_id).attachments
    assert source.read_bytes() == original


def test_expense_tree_expands_and_opens_child_voucher(workspace, tmp_path):
    window, store, batch_id = workspace
    expense = store.create_expense(batch_id, "日常", title="耗材采购")
    attachments = []
    for name, amount in (("材料一.pdf", 120), ("材料二.pdf", 130)):
        source = tmp_path / name
        write_pdf(source, amount)
        attachment, _ = store.import_file(batch_id, "日常", source, expense.id)
        attachments.append(attachment)
    window.refresh(("expense", expense.id))
    lane = window.lanes["日常"]
    parent = lane.topLevelItem(0)
    assert parent.childCount() == 2 and not parent.isExpanded()
    assert parent.icon(0).cacheKey() == window.status_icons["pending"].cacheKey()

    lane.expandItem(parent)
    lane.setCurrentItem(parent.child(1))
    assert window.selected == ("attachment", attachments[1].id)
    assert window.current_attachment.id == attachments[1].id
    window.refresh()
    parent = lane.topLevelItem(0)
    assert parent.isExpanded() and lane.currentItem() is parent.child(1)
    lane.collapseItem(parent)
    assert window.selected_keys() == [("expense", expense.id)]


def test_duplicate_import_displays_one_dialog_and_returns(qt, workspace, tmp_path):
    window, store, batch_id = workspace
    source = tmp_path / "原名.pdf"
    write_pdf(source, 420)
    original, _ = store.import_file(batch_id, "日常", source)
    alias = tmp_path / "重命名.pdf"
    alias.write_bytes(source.read_bytes())
    seen = []

    def dismiss():
        dialog = qt.activeModalWidget()
        seen.append((dialog.windowTitle(), dialog.text(), dialog.defaultButton().text()))
        QTest.keyClick(dialog, Qt.Key.Key_Return)

    QTimer.singleShot(0, dismiss)
    window.import_files("其他", [alias, source], None)
    (existing,) = store.snapshot(batch_id).attachments
    assert existing == original
    assert len(seen) == 1
    assert seen[0][0] == "重复附件" and seen[0][2] == "知道了"
    assert source.name in seen[0][1] and alias.name in seen[0][1]

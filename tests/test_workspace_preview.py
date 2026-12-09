from pathlib import Path
from threading import Event
from time import monotonic

import pytest
from PIL import Image
from pypdf import PdfWriter
from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtTest import QTest

from reimbursement import ui
from reimbursement.preview_text import PreviewText, TextGlyph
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


def _position(preview, x, y):
    rect = preview.image.pixmap_rect()
    return QPoint(round(rect.left() + x * rect.width()), round(rect.top() + y * rect.height()))


def _glyph(start, x, y):
    return TextGlyph(start, start + 1, ((x, y), (x + 0.025, y), (x + 0.025, y + 0.045), (x, y + 0.045)))


def test_preview_selects_and_copies_after_zoom_scroll_and_popup(qt, workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    source = tmp_path / "文字样本.png"
    Image.new("RGB", (2400, 1050), "white").save(source)
    item, _ = store.import_file(batch_id, "日常", source)
    window.search.setText("文字样本")
    window.refresh(("attachment", item.id))
    assert window.pool.waitForDone(5000)
    qt.processEvents()

    result = PreviewText("89.50 元\n已付款", (
        *(_glyph(i, 0.3 + 0.03 * i, 0.28) for i in range(5)),
        _glyph(6, 0.475, 0.28),
        *(_glyph(i, 0.3 + 0.03 * (i - 8), 0.34) for i in range(8, 11)),
    ), "ocr")
    calls = []

    def extract(path, page, model_dir, *, force_ocr=False):
        calls.append((path, page))
        return result

    monkeypatch.setattr(ui, "extract_preview_text", extract)
    window.preview_text_toggle.click()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    preview = window.preview
    assert preview.page_text is result
    assert "OCR" in window.preview_text_status.text()
    assert not window.preview_copy.isEnabled()
    window.zoom_actual.click()
    window.zoom_in.click()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    assert preview.pixmap.width() > preview.base_width

    first = _position(preview, 0.312, 0.303)
    third = _position(preview, 0.372, 0.303)
    preview.ensureVisible(first.x(), first.y(), 70, 30)
    assert preview.horizontalScrollBar().value() > 0 and preview.verticalScrollBar().value() > 0
    assert preview.viewport().rect().contains(preview.image.mapTo(preview.viewport(), first))
    QTest.mousePress(preview.image, Qt.MouseButton.LeftButton, pos=third)
    QTest.mouseMove(preview.image, first)
    QTest.mouseRelease(preview.image, Qt.MouseButton.LeftButton, pos=first)
    assert preview.selected_text() == "89."
    assert window.preview_copy.isEnabled()
    snapshot = preview.image.grab()
    ratio = snapshot.devicePixelRatio()
    highlighted = snapshot.toImage().pixelColor(round(first.x() * ratio), round(first.y() * ratio))
    assert highlighted.blue() > highlighted.red()
    QTest.keyClick(preview.image, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert qt.clipboard().text() == "89."

    window.search.setFocus()
    window.search.selectAll()
    QTest.keyClick(window.search, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert qt.clipboard().text() == "文字样本"
    assert preview.selected_text() == "89."
    window.preview_expand.click()
    assert window.preview_dialog is not None
    window.zoom_fit.click()
    qt.processEvents()
    assert preview.selected_text() == "89."
    first = _position(preview, 0.312, 0.303)
    last = _position(preview, 0.372, 0.363)
    QTest.mousePress(preview.image, Qt.MouseButton.LeftButton, pos=first)
    QTest.mouseMove(preview.image, last)
    QTest.mouseRelease(preview.image, Qt.MouseButton.LeftButton, pos=last)
    window.preview_copy.click()
    assert qt.clipboard().text() == "89.50 元\n已付款"
    assert window.preview_text_status.text() == "已复制所选文字"
    QTest.mouseDClick(preview.image, Qt.MouseButton.LeftButton, pos=first)
    assert window.preview_dialog is not None
    QTest.keyClick(window.preview_dialog, Qt.Key.Key_Escape)
    assert window.preview_dialog is None

    window.preview_text_toggle.click()
    assert preview.selected_text() == "" and not window.preview_copy.isEnabled()
    window.preview_text_toggle.click()
    assert preview.page_text is result
    assert calls == [(item.path, 0)]


def test_preview_discards_old_page_text_and_reuses_it_on_return(qt, workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    source = tmp_path / "两页.pdf"
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(400, 260)
    writer.write(source)
    item, _ = store.import_file(batch_id, "日常", source)
    window.refresh(("attachment", item.id))
    assert window.pool.waitForDone(5000)
    qt.processEvents()

    started, release = Event(), Event()
    results = [PreviewText("甲", (_glyph(0, 0.3, 0.3),), "pdf"),
               PreviewText("乙", (_glyph(0, 0.3, 0.3),), "pdf")]
    forced = PreviewText("丙", (_glyph(0, 0.3, 0.3),), "ocr")
    calls = []

    def extract(path, page, model_dir, *, force_ocr=False):
        calls.append((page, force_ocr))
        if force_ocr:
            return forced
        if page == 0:
            started.set()
            assert release.wait(5)
        return results[page]

    monkeypatch.setattr(ui, "extract_preview_text", extract)
    try:
        window.preview_text_toggle.click()
        assert started.wait(2)
        window.next_page.click()
        deadline = monotonic() + 3
        while window.preview.page_text is None and monotonic() < deadline:
            QTest.qWait(15)
        assert window.preview.page_text is results[1]
    finally:
        release.set()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    assert window.preview.page_text is results[1]
    assert not window.preview_copy.isEnabled()

    window.previous.click()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    assert window.preview.page_text is results[0]
    assert calls == [(0, False), (1, False)]

    assert window.preview_ocr.isVisible()
    window.preview_ocr.click()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    assert window.preview.page_text is forced
    assert window.preview_ocr.text() == "使用 PDF 原文"
    window.next_page.click()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    assert window.preview.page_text is results[1]
    window.previous.click()
    assert window.pool.waitForDone(5000)
    qt.processEvents()
    assert window.preview.page_text is forced
    window.preview_ocr.click()
    assert window.preview.page_text is results[0]
    window.preview_ocr.click()
    assert window.preview.page_text is forced
    assert calls == [(0, False), (1, False), (0, True)]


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

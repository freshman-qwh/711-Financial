from PySide6.QtWidgets import QTreeWidgetItem

from reimbursement.ui import Lane, STYLE


def test_attachment_selection_marks_only_its_parent(qt):
    lane = Lane("差旅")
    lane.setStyleSheet(STYLE)
    lane.resize(250, 220)
    first = QTreeWidgetItem(lane, ["项目 A"])
    second = QTreeWidgetItem(lane, ["项目 B"])
    first_file = QTreeWidgetItem(first, ["发票.pdf"])
    second_file = QTreeWidgetItem(second, ["行程单.pdf"])
    lane.expandAll()
    lane.show()

    def row_color(item):
        rect = lane.visualItemRect(item)
        frame = lane.viewport().grab()
        scale = frame.devicePixelRatio()
        return frame.toImage().pixelColor(round((rect.right() - 10) * scale), round(rect.center().y() * scale))

    try:
        lane.setCurrentItem(first_file)
        assert row_color(first) == lane.CONTEXT_HIGHLIGHT
        assert row_color(first_file) != lane.CONTEXT_HIGHLIGHT
        assert row_color(second) != lane.CONTEXT_HIGHLIGHT
        assert lane.selectedItems() == [first_file]

        lane.setCurrentItem(second_file)
        assert row_color(first) != lane.CONTEXT_HIGHLIGHT
        assert row_color(second) == lane.CONTEXT_HIGHLIGHT
        assert lane.selectedItems() == [second_file]

        second.setExpanded(False)
        assert row_color(second) != lane.CONTEXT_HIGHLIGHT
        assert lane.selectedItems() == [second]

        lane.setCurrentItem(first_file)
        lane.clear()
        lane.setCurrentItem(QTreeWidgetItem(lane, ["待归项目的附件"]))
        assert row_color(lane.topLevelItem(0)) != lane.CONTEXT_HIGHLIGHT
    finally:
        lane.close()

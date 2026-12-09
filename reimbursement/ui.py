from collections import OrderedDict
from dataclasses import replace
from datetime import date
from functools import partial
import json
import os
from pathlib import Path
from sqlite3 import Error as DatabaseError

from PySide6.QtCore import QByteArray, QDate, QEvent, QMimeData, QObject, QPointF, QRect, QRunnable, QThreadPool, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QFontDatabase, QIcon, QKeySequence, QPainter, QPixmap, QPolygonF, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCalendarWidget, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QStyle, QStyleOptionComboBox, QTabWidget, QTextBrowser, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .export_completion import show_export_completed
from .exporter import WORKBOOK_NAME, build_plan, export_plan, is_existing_combined_pdf, preview_expense_files
from .field_suggestions import suggest_expense_fields, suggest_expense_title
from .grouping import suggest_groups
from .grouping_dialog import GroupingDialog
from .importing import scan_import_paths
from .models import CATEGORIES, EXPENSE_KINDS, KINDS, STATUS_LABELS, Expense, money, parse_cents, voucher_total_cents
from .preview_text import extract_preview_text
from .recognition import PREVIEW_MAX_ZOOM_SIDE, recognize, render_preview
from .store import PendingExpenseDraft

MIME = "application/x-reimbursement-items"
KEY = Qt.ItemDataRole.UserRole
PROJECT_STATUS_LABELS = {**STATUS_LABELS, "archived": "仅附材料"}

STYLE = """
QMainWindow, QWidget#workspace, QDialog { background: #edf2f8; }
QWidget { font-size: 13px; color: #172b45; }
QLabel { background: transparent; }
QLabel#headline { font-size: 21px; font-weight: 700; }
QLabel#heading { font-size: 17px; font-weight: 700; }
QLabel#total { font-size: 25px; font-weight: 700; color: #123f81; }
QLabel#laneTotal { font-size: 16px; font-weight: 600; color: #123f81; }
QLabel#sectionTitle { font-weight: 700; }
QLabel#muted { color: #42566e; }
QFrame#panel { background: #ffffff; border: 1px solid #cbd7e5; border-radius: 9px; }
QFrame#tripCard { background: #edf4ff; border: 1px solid #a3bce0; border-radius: 6px; }
QFrame#welcomeHero { background: #142d50; border-radius: 14px; }
QLabel#welcomeTitle { font-size: 34px; font-weight: 700; color: #ffffff; }
QLabel#welcomeCopy { font-size: 16px; color: #e0eafb; }
QPushButton#welcomeStart {
    background: #b9d6ff; color: #102b54; border-color: #b9d6ff;
    font-size: 16px; font-weight: 700; padding: 10px 26px;
}
QPushButton#welcomeStart:hover { background: #d7e7ff; }
QPushButton#welcomeStart:pressed { background: #9ac1fa; }
QPushButton#welcomeStart:focus { border-color: #142d50; }
QLabel#exampleTitle { font-size: 23px; font-weight: 700; }
QLabel#exampleAmount { font-size: 24px; font-weight: 700; color: #1552bd; }
QLabel#exampleTotal { color: #123f81; font-weight: 700; }
QFrame#firstSteps { background: #e3eeff; border: 1px solid #a3bce0; border-radius: 7px; }
QLabel#guideTitle { font-size: 14px; font-weight: 700; color: #123f81; }
QLabel#guideCopy { color: #294765; }
QLabel#detailStatus { font-weight: 700; padding: 3px 8px; border-radius: 5px; }
QLabel#detailStatus[state="included"] { color: #115c3b; background: #e0f3e8; }
QLabel#detailStatus[state="pending"] { color: #754700; background: #fff0cf; }
QLabel#detailStatus[state="unassigned"], QLabel#detailStatus[state="archived"] {
    color: #324f70; background: #e5edf7;
}
QTreeWidget#trips { background: #ffffff; border: 0; }
QTreeWidget#trips::item { padding: 4px; }
QTreeWidget#trips::item:selected { background: #cfe2ff; color: #102c57; }
QHeaderView::section { background: #eaf0f8; border: 0; padding: 4px; color: #42566e; font-weight: 600; }
QPushButton, QComboBox, QLineEdit {
    background: #ffffff; color: #172b45; border: 1px solid #8095ad;
    border-radius: 5px; padding: 5px 9px; min-height: 20px;
}
QLineEdit { placeholder-text-color: #485f77; selection-color: #ffffff; selection-background-color: #1552bd; }
NoWheelComboBox { padding-right: 24px; }
NoWheelComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 20px; border: 0; }
QPushButton:hover, QComboBox:hover { background: #eaf2ff; border-color: #1552bd; }
QPushButton:pressed, QPushButton#previewTextMode:checked { background: #d5e6ff; border-color: #1552bd; }
QPushButton[major="true"] { font-size: 14px; font-weight: 600; padding: 8px 12px; min-height: 22px; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus { border: 2px solid #1552bd; }
QPushButton#primary, QPushButton#newExpense[hasMaterials="true"] {
    color: #ffffff; background: #1552bd; border-color: #1552bd; font-weight: 700;
}
QPushButton#primary:hover, QPushButton#newExpense[hasMaterials="true"]:hover {
    background: #1247a5; border-color: #1247a5;
}
QPushButton#primary:pressed, QPushButton#newExpense[hasMaterials="true"]:pressed {
    background: #0d377f; border-color: #0d377f;
}
QPushButton#primary:focus, QPushButton#newExpense[hasMaterials="true"]:focus { border-color: #102c57; }
QPushButton#primary[waitingForFirstProject="true"]:enabled {
    color: #123f81; background: #ffffff; border-color: #8095ad; font-weight: 600;
}
QPushButton#primary[waitingForFirstProject="true"]:hover { background: #eaf2ff; border-color: #1552bd; }
QPushButton#primary[waitingForFirstProject="true"]:focus { border-color: #1552bd; }
QPushButton#addAttachment { color: #123f81; background: #eaf2ff; border-color: #698aba; }
QPushButton#addAttachment:hover { background: #d5e6ff; border-color: #1552bd; }
QPushButton:disabled, QPushButton#primary:disabled, QComboBox:disabled {
    color: #5d6d81; background: #e5ebf2; border-color: #c2cedd;
}
QListWidget, QTreeWidget#lane { background: #ffffff; border: 0; }
QListWidget::item { padding: 7px; border-bottom: 1px solid #dbe4ef; }
QTreeWidget#lane::item { padding: 6px 3px; border-bottom: 1px solid #dbe4ef; }
QListWidget::item:selected, QTreeWidget#lane::item:selected { background: #cfe2ff; color: #102c57; }
QListWidget::item:focus, QTreeWidget#lane::item:focus { border: 1px solid #1552bd; }
QScrollArea { border: 0; background: #ffffff; }
QWidget#formContent { background: #ffffff; }
QLabel#previewImage { background: #edf2f8; color: #42566e; padding: 8px; }
QMenu { background: #ffffff; border: 1px solid #8095ad; padding: 4px; }
QMenu::item { padding: 8px 20px; }
QMenu::item:selected { background: #cfe2ff; }
QMenu::item:disabled { color: #5d6d81; }
QMenu::separator { height: 1px; background: #cbd7e5; margin: 4px 8px; }
QStatusBar { color: #42566e; background: #edf2f8; }
QTabWidget#details::pane { border: 0; border-top: 1px solid #cbd7e5; }
QTabWidget#details QTabBar::tab {
    background: #edf2f8; color: #42566e; padding: 6px 15px; margin-right: 4px;
    border-top-left-radius: 5px; border-top-right-radius: 5px;
}
QTabWidget#details QTabBar::tab:selected {
    background: #d5e6ff; color: #123f81; border-bottom: 2px solid #1552bd; font-weight: 700;
}
QPushButton#exportNameJump { color: #123f81; padding: 2px 6px; }
QFrame#previewRule { color: #cbd7e5; }
QFrame#projectEditor { border: 3px solid transparent; border-radius: 7px; }
QFrame#projectEditor[creating="true"] { border-color: #1552bd; }
QLabel#entryHint { color: #123f81; font-weight: 600; background: #e3eeff; padding: 5px; border-radius: 4px; }
QWidget#recognitionDetail { background: #edf2f8; border-radius: 5px; }
"""


def button(label, action, primary=False, *, large=False):
    item = QPushButton(label)
    item.setProperty("major", primary or large)
    if primary:
        item.setObjectName("primary")
    item.clicked.connect(action)
    return item


def configure_font():
    families = QFontDatabase.families()
    name = next((family for family in ("Microsoft YaHei UI", "Microsoft YaHei", "SimSun") if family in families), None)
    if name is None:
        path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"
        if path.is_file():
            added = QFontDatabase.addApplicationFont(str(path))
            name = next(iter(QFontDatabase.applicationFontFamilies(added)), None) if added >= 0 else None
    if name is not None:
        QApplication.setFont(QFont(name, 9))


def label(text="", style=""):
    item = QLabel(text)
    item.setTextFormat(Qt.TextFormat.PlainText)
    item.setWordWrap(True)
    if style:
        item.setObjectName(style)
    return item


def set_style_property(widget, name, value):
    if widget.property(name) != value:
        widget.setProperty(name, value)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


class NoWheelComboBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, self,
        ).center()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#42566e") if self.isEnabled() else QColor("#5d6d81"))
        painter.drawPolyline(QPolygonF([
            QPointF(arrow.x() - 4, arrow.y() - 2),
            QPointF(arrow.x(), arrow.y() + 2),
            QPointF(arrow.x() + 4, arrow.y() - 2),
        ]))
        painter.end()


def choices(items, current=None):
    item = NoWheelComboBox()
    for text, value in items:
        item.addItem(text, value)
    index = item.findData(current)
    if index != -1:
        item.setCurrentIndex(index)
    return item


def edit(text="", hint=""):
    item = QLineEdit(text)
    item.setPlaceholderText(hint)
    return item


def detail_form():
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget(objectName="formContent")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(2, 8, 2, 4)
    layout.setSpacing(8)
    scroll.setWidget(content)
    return scroll, layout


def clear_widgets(layout):
    while layout.count():
        element = layout.takeAt(0)
        widget = element.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
        elif element.layout() is not None:
            clear_widgets(element.layout())


class DateField(QWidget):
    """An optional ISO date with manual entry and a calendar."""

    edited = Signal()

    def __init__(self, value=""):
        super().__init__()
        self.calendar_dialog = None
        self.entry = edit(value, "YYYY-MM-DD")
        self.entry.textEdited.connect(lambda _: self.edited.emit())
        self.setFocusProxy(self.entry)
        self.calendar_button = button("日历", self.choose_date)
        self.calendar_button.setAccessibleName("打开日历选择日期")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.entry, 1)
        row.addWidget(self.calendar_button)

    def text(self):
        return self.entry.text()

    def setText(self, value):
        self.entry.setText(value)

    def choose_date(self):
        if self.calendar_dialog is not None:
            return
        dialog = QDialog(self)
        self.calendar_dialog = dialog
        dialog.setWindowTitle("选择日期")
        layout = QVBoxLayout(dialog)
        calendar = QCalendarWidget(dialog)
        layout.addWidget(calendar)
        calendar.setGridVisible(True)
        selected = QDate.fromString(self.text(), Qt.DateFormat.ISODate)
        calendar.setSelectedDate(selected if selected.isValid() else QDate.currentDate())

        def select(value):
            self.edited.emit()
            self.setText(value.toString(Qt.DateFormat.ISODate))
            dialog.accept()

        def clear_dialog():
            self.calendar_dialog = None
            dialog.deleteLater()

        calendar.clicked.connect(select)
        calendar.activated.connect(select)
        dialog.finished.connect(clear_dialog)
        dialog.adjustSize()
        point = self.calendar_button.mapToGlobal(self.calendar_button.rect().bottomRight())
        bounds = self.screen().availableGeometry()
        dialog.move(
            max(bounds.left(), min(point.x() - dialog.width(), bounds.right() - dialog.width())),
            max(bounds.top(), min(point.y(), bounds.bottom() - dialog.height())),
        )
        dialog.open()


class ProjectExportPreview(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        layout.addWidget(label("拟导出文件名", "sectionTitle"))
        self.summary = label("", "muted")
        self.summary.setAccessibleName("拟导出文件名")
        self.details = label("", "muted")
        self.details.setAccessibleName("完整导出文件名")
        for item in (self.summary, self.details):
            item.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.toggle = QPushButton()
        self.toggle.setCheckable(True)
        self.toggle.toggled.connect(self.update_details)
        layout.addWidget(self.summary)
        layout.addWidget(self.toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.details)

    def update_details(self):
        self.details.setVisible(self.toggle.isChecked() and bool(self.details.text()))

    def show_files(self, preview):
        existing = {item.id for item in preview.taxi_merge.existing}
        names = []
        for output in preview.files:
            name = Path(output.relative_path).name
            if any(item.id in existing for item in output.attachments):
                name += "（已有合并件）"
            names.append(name)

        merged = next((output for output in preview.merged_files if len(output.attachments) == 2), None)
        if merged:
            invoice, itinerary = preview.taxi_merge.page_counts
            invoice_pages = "第 1 页" if invoice == 1 else f"第 1–{invoice} 页"
            itinerary_pages = f"第 {invoice + 1} 页" if itinerary == 1 else f"第 {invoice + 1}–{invoice + itinerary} 页"
            summary = [Path(merged.relative_path).name, f"导出勾选合并时 · 发票{invoice_pages} + 行程单{itinerary_pages}"]
            details = names
            toggle_text = "分开导出的文件名"
        else:
            summary = names[:2]
            # Keep the merge status visible even when the combined PDF is below the fold.
            if existing and not any("（已有合并件）" in name for name in summary):
                summary = ["已有合并件 · 保留原 PDF", *summary]
            details = names[2:]
            toggle_text = f"其余 {len(details)} 个文件名"
        self.summary.setText("\n".join(summary))
        self.details.setText("\n".join(details))
        self.toggle.setText(toggle_text)
        self.toggle.setVisible(bool(details))
        self.update_details()
        self.setVisible(bool(names))


def form_dialog(parent, title, rows):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setMinimumWidth(420)
    layout = QFormLayout(dialog)
    for name, control in rows:
        layout.addRow(name, control)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确定")
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)
    return dialog


class JobSignals(QObject):
    succeeded = Signal(object)
    failed = Signal(str)


class Job(QRunnable):
    def __init__(self, action):
        super().__init__()
        self.action = action
        self.signals = JobSignals()

    def run(self):
        try:
            result = self.action()
        except Exception as error:
            self.signals.failed.emit(str(error))
        else:
            self.signals.succeeded.emit(result)


class Lane(QTreeWidget):
    dropped_files = Signal(str, list, object)
    dropped_items = Signal(str, list, object)
    delete_requested = Signal()
    CONTEXT_HIGHLIGHT = QColor("#eef6fd")

    def __init__(self, category):
        super().__init__()
        self.category = category
        self.setObjectName("lane")
        self.setHeaderHidden(True)
        self.setIndentation(16)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setMinimumWidth(143)
        self.setAccessibleName(category + "报销项目与附件")
        self.currentItemChanged.connect(lambda: self.viewport().update())
        self.itemSelectionChanged.connect(lambda: self.viewport().update())
        self.itemCollapsed.connect(self.hide_child_selection)
        self.empty_label = label("", "muted")
        self.empty_label.setParent(self.viewport())
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.empty_label.hide()

    def show_empty_message(self, text):
        self.empty_label.setText(text)
        self.empty_label.setGeometry(self.viewport().rect().adjusted(8, 8, -8, -8))
        self.empty_label.setVisible(bool(text))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "empty_label"):
            self.empty_label.setGeometry(self.viewport().rect().adjusted(8, 8, -8, -8))

    def drawRow(self, painter, option, index):
        current = self.currentIndex()
        if current.parent() == index and self.selectionModel().isSelected(current):
            painter.fillRect(option.rect, self.CONTEXT_HIGHLIGHT)
        super().drawRow(painter, option, index)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Delete and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            if not event.isAutoRepeat() and self.selectedItems():
                self.delete_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def hide_child_selection(self, item):
        current = self.currentItem()
        if current is not None and current.parent() == item:
            self.setCurrentItem(item)
        for index in range(item.childCount()):
            item.child(index).setSelected(False)

    def startDrag(self, supported_actions):
        items = [item.data(0, KEY) for item in self.selectedItems()]
        if not items:
            return
        mime = QMimeData()
        mime.setData(MIME, QByteArray(json.dumps(items).encode("utf-8")))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasUrls():
            if not event.possibleActions() & Qt.DropAction.CopyAction:
                event.ignore()
                return
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        elif mime.hasFormat(MIME):
            event.acceptProposedAction()
        else:
            return
        if not self.viewport().styleSheet():
            self.viewport().setStyleSheet("background-color: #eaf4ff;")

    dragMoveEvent = dragEnterEvent

    def dragLeaveEvent(self, event):
        self.viewport().setStyleSheet("")
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.viewport().setStyleSheet("")
        row = self.itemAt(event.position().toPoint())
        mime = event.mimeData()
        if mime.hasUrls():
            if not event.possibleActions() & Qt.DropAction.CopyAction:
                event.ignore()
                return
            files = [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]
            target = row.data(0, KEY) if row is not None and row.parent() is None else None
            if target is not None and target[0] != "expense":
                target = None
            self.dropped_files.emit(self.category, files, target)
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        elif mime.hasFormat(MIME):
            if row is not None and row.parent() is not None:
                row = row.parent()
            target = row.data(0, KEY) if row is not None else None
            keys = json.loads(bytes(mime.data(MIME)))
            self.dropped_items.emit(self.category, keys, target)
            event.acceptProposedAction()


def status_icon(mark, color):
    pixmap = QPixmap(18, 18)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setPen(QColor(color))
    painter.setFont(QFont("Segoe UI Symbol", 11))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, mark)
    painter.end()
    return QIcon(pixmap)


class PreviewImage(QLabel):
    def __init__(self):
        super().__init__(objectName="previewImage")
        self.highlight = ()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setAccessibleName("附件原件预览")

    def pixmap_rect(self):
        pixmap = self.pixmap()
        if pixmap.isNull():
            return QRect()
        margin = self.margin()
        contents = self.contentsRect().adjusted(margin, margin, -margin, -margin)
        return QStyle.alignedRect(self.layoutDirection(), self.alignment(), pixmap.deviceIndependentSize().toSize(), contents)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.highlight:
            return
        rect = self.pixmap_rect()
        painter = QPainter(self)
        painter.setClipRect(rect.intersected(self.contentsRect()))
        painter.translate(rect.x(), rect.y())
        painter.scale(rect.width(), rect.height())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(39, 111, 223, 96))
        for polygon in self.highlight:
            painter.drawPolygon(polygon)
        painter.end()


class Preview(QScrollArea):
    zoom_changed = Signal()
    detail_requested = Signal()
    expand_requested = Signal()
    selection_changed = Signal(bool)
    MIN_ZOOM = 0.05
    MAX_ZOOM = 2.0

    def __init__(self):
        super().__init__()
        self.image = PreviewImage()
        self.pixmap = QPixmap()
        self.base_width = 0
        self.zoom = None
        self.detail_pending = False
        self.text_mode = False
        self.page_text = None
        self.text_shapes = ()
        self.selection = None
        self.drag_anchor = None
        self.setWidgetResizable(True)
        self.setWidget(self.image)
        self.image.installEventFilter(self)
        self.viewport().installEventFilter(self)
        self.setToolTip("双击预览放大查看")
        # Let the form and its actions keep their room at the minimum window height.
        self.setMinimumHeight(48)

    def eventFilter(self, watched, event):
        if self.text_mode and watched is self.image:
            event_type = event.type()
            if event_type in (QEvent.Type.UngrabMouse, QEvent.Type.FocusOut):
                self.drag_anchor = None
            if event_type == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.image.setFocus(Qt.FocusReason.MouseFocusReason)
                self.drag_anchor = self.text_index(event.position())
                self.set_selection(None if self.drag_anchor is None else (self.drag_anchor, self.drag_anchor))
                return True
            if event_type == QEvent.Type.MouseMove and self.drag_anchor is not None:
                self.extend_selection(event.position())
                return True
            if event_type == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                if self.drag_anchor is not None:
                    self.extend_selection(event.position())
                    self.drag_anchor = None
                return True
        if (watched in (self.image, self.viewport()) and event.type() == QEvent.Type.MouseButtonDblClick
                and event.button() == Qt.MouseButton.LeftButton and self.base_width):
            if not self.text_mode:
                self.expand_requested.emit()
            return True
        return super().eventFilter(watched, event)

    def set_text_mode(self, enabled):
        self.text_mode = enabled
        self.image.setCursor(Qt.CursorShape.IBeamCursor if enabled else Qt.CursorShape.ArrowCursor)
        if not enabled:
            self.set_page_text(None)

    def set_page_text(self, result):
        self.drag_anchor = None
        self.set_selection(None)
        self.page_text = result
        self.text_shapes = tuple(
            QPolygonF([QPointF(x, y) for x, y in glyph.points]) for glyph in result.glyphs
        ) if result else ()

    def text_index(self, point, *, nearest=False):
        rect = self.image.pixmap_rect()
        if rect.isEmpty() or (not nearest and not rect.contains(point.toPoint())):
            return None
        normalized = QPointF((point.x() - rect.x()) / rect.width(), (point.y() - rect.y()) / rect.height())
        best_index = None
        best_distance = float("inf")
        for index, shape in enumerate(self.text_shapes):
            if shape.containsPoint(normalized, Qt.FillRule.OddEvenFill):
                return index
            if nearest:
                bounds = shape.boundingRect()
                dx = max(bounds.left() - normalized.x(), 0.0, normalized.x() - bounds.right()) * rect.width()
                dy = max(bounds.top() - normalized.y(), 0.0, normalized.y() - bounds.bottom()) * rect.height()
                distance = dx * dx + dy * dy
                if distance < best_distance:
                    best_distance, best_index = distance, index
        return best_index

    def extend_selection(self, point):
        end = self.text_index(point, nearest=True)
        if end is not None:
            self.set_selection((min(self.drag_anchor, end), max(self.drag_anchor, end)))

    def set_selection(self, selection):
        if self.selection == selection:
            return
        self.selection = selection
        self.image.highlight = self.text_shapes[selection[0]:selection[1] + 1] if selection else ()
        self.image.update()
        self.selection_changed.emit(bool(selection))

    def selected_text(self):
        if self.selection is None:
            return ""
        first, last = self.selection
        glyphs = self.page_text.glyphs
        return self.page_text.text[glyphs[first].start:glyphs[last].end]

    def message(self, text):
        self.set_page_text(None)
        self.pixmap = QPixmap()
        self.base_width = 0
        self.detail_pending = False
        self.image.setMinimumSize(0, 0)
        self.image.setText(text)
        self.zoom_changed.emit()

    def show_page(self, png, *, detailed=False):
        pixmap = QPixmap()
        if not pixmap.loadFromData(png):
            if not detailed:
                self.message("无法显示预览。")
            return False
        if not detailed:
            self.base_width = pixmap.width()
        if not detailed or pixmap.width() > self.pixmap.width():
            self.pixmap = pixmap
            self.rescale()
        return True

    def display_width(self):
        if self.zoom is not None:
            return max(1, round(self.base_width * self.zoom))
        # Reserve room for the scrollbar so fit width stays stable as it appears.
        padding = 2 * (self.image.frameWidth() + self.image.margin())
        available = self.width() - self.verticalScrollBar().sizeHint().width() - padding
        return max(1, min(available, self.base_width))

    def zoom_ratio(self):
        return self.display_width() / self.base_width if self.base_width else 0

    def set_zoom(self, zoom):
        self.zoom = zoom
        self.rescale()

    def change_zoom(self, factor):
        if self.base_width:
            self.set_zoom(min(self.MAX_ZOOM, max(self.MIN_ZOOM, self.zoom_ratio() * factor)))

    def rescale(self):
        if not self.pixmap.isNull():
            width = self.display_width()
            scaled = self.pixmap.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
            self.image.setPixmap(scaled)
            padding = 2 * (self.image.frameWidth() + self.image.margin())
            self.image.setMinimumSize(scaled.width() + padding, scaled.height() + padding)
            if width > self.pixmap.width() and not self.detail_pending:
                self.detail_pending = True
                self.detail_requested.emit()
        self.zoom_changed.emit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.rescale()


class MainWindow(QMainWindow):
    def __init__(self, store, model_dir, protected_roots=()):
        configure_font()
        super().__init__()
        self.store = store
        self.model_dir = model_dir
        self.protected_roots = protected_roots
        self.batch_id = None
        self.snapshot = None
        self.selected = None
        self.new_expense_draft = None
        self.new_expense_items = ()
        self.category = CATEGORIES[0]
        self.lanes = {}
        self.lane_labels = {}
        self.import_buttons = []
        self.folder_import_buttons = []
        self.jobs = set()
        self.ocr_jobs = {}
        self.grouping_wait_batch = None
        self.grouping_in_progress = False
        self.group_resume_timer = QTimer(self)
        self.group_resume_timer.setSingleShot(True)
        self.group_resume_timer.timeout.connect(self.open_smart_grouping)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.stopping = False
        self.preview_key = None
        self.preview_text_cache = OrderedDict()
        self.pending_preview_text = set()
        self.preview_forced_ocr = set()
        self.current_attachment = None
        self.capture_voucher = None
        self.prefill_voucher = None
        self.page = 0
        self.page_count = 0
        self.trip_field_refresh = None

        self.setWindowTitle("课题组报销整理")
        self.resize(1180, 760)
        self.setMinimumSize(940, 600)
        self.setStyleSheet(STYLE)
        central = QWidget(objectName="workspace")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(16, 14, 16, 8)
        layout.setSpacing(12)

        title = QHBoxLayout()
        app_title = label("课题组报销整理", "headline")
        app_title.setWordWrap(False)
        title.addWidget(app_title)
        self.batch_controls = QWidget()
        batch_controls = QHBoxLayout(self.batch_controls)
        batch_controls.setContentsMargins(0, 0, 0, 0)
        batch_controls.addStretch(1)
        batch_controls.addWidget(label("批次", "sectionTitle"))
        self.batch_picker = NoWheelComboBox()
        self.batch_picker.setMinimumWidth(200)
        self.batch_picker.setMaximumWidth(400)
        self.batch_picker.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.batch_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.batch_picker.setAccessibleName("选择报销批次")
        self.batch_picker.currentIndexChanged.connect(self.choose_batch)
        batch_controls.addWidget(self.batch_picker, 1)
        batch_controls.addWidget(button("新建批次", self.edit_batch))
        more = QPushButton("更多")
        menu = QMenu(more)
        self.edit_batch_action = menu.addAction("编辑当前批次", lambda: self.edit_batch(True))
        self.trips_action = menu.addAction("管理差旅行程", self.manage_trips)
        self.recognize_batch_action = menu.addAction("重新识别本批附件", self.recognize_batch)
        menu.addSeparator()
        menu.addAction("补件提示设置", self.edit_settings)
        menu.addSeparator()
        self.delete_batch_action = menu.addAction("删除当前批次…", self.delete_batch)
        more.setMenu(menu)
        batch_controls.addWidget(more)
        self.export_button = button("预览并导出", self.open_export, True)
        self.export_button.setToolTip("导出整个批次已保存的内容，不受搜索和筛选影响；可选文件夹或 ZIP 压缩包")
        batch_controls.addWidget(self.export_button)
        title.addWidget(self.batch_controls, 1)
        help_button = button("使用说明", self.show_help)
        help_button.setToolTip("查看整理流程和键盘快捷键（F1）")
        title.addWidget(help_button, alignment=Qt.AlignmentFlag.AlignRight)
        QShortcut(QKeySequence("F1"), self, activated=self.show_help)
        layout.addLayout(title)

        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.welcome_page = self.build_welcome_page()
        self.pages.addWidget(self.welcome_page)
        self.workbench_page = QWidget()
        self.pages.addWidget(self.workbench_page)
        workbench = QVBoxLayout(self.workbench_page)
        workbench.setContentsMargins(0, 0, 0, 0)
        workbench.setSpacing(10)

        overview = QFrame(objectName="panel")
        overview_layout = QHBoxLayout(overview)
        overview_layout.setContentsMargins(14, 10, 14, 10)
        overview_layout.addWidget(label("已计入合计", "sectionTitle"))
        self.summary = label("", "total")
        self.summary.setWordWrap(False)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        overview_layout.addWidget(self.summary)
        overview_layout.addStretch()
        self.progress_label = label("", "sectionTitle")
        self.progress_label.setWordWrap(False)
        overview_layout.addWidget(self.progress_label)
        self.smart_group_overview_button = button("智能归组", self.open_smart_grouping, primary=True)
        self.smart_group_overview_button.setToolTip("为本批次的待整理附件匹配凭证并建议项目")
        overview_layout.addWidget(self.smart_group_overview_button)
        workbench.addWidget(overview)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(10)
        workbench.addWidget(split, 1)
        board = QWidget()
        board_layout = QVBoxLayout(board)
        board_layout.setContentsMargins(0, 0, 0, 0)
        board_layout.setSpacing(8)
        filters = QHBoxLayout()
        board_title = label("报销项目与附件", "sectionTitle")
        board_title.setWordWrap(False)
        filters.addWidget(board_title)
        self.search = edit("", "搜索  ·  Ctrl+F")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("搜索项目或附件")
        self.search.setToolTip("按项目名称、备注、日期、行程或原文件名查找；不改变批次合计")
        self.status_filter = choices([
            ("全部状态", "all"), ("待整理附件", "unassigned"),
            ("待核对项目", "pending"), ("已计入项目", "included"),
            ("仅附材料", "archived"),
        ])
        self.status_filter.setAccessibleName("按处理状态筛选")
        self.clear_filter_button = button("清除筛选", self.clear_filters)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.status_filter)
        filters.addWidget(self.clear_filter_button)
        board_layout.addLayout(filters)
        self.search.textChanged.connect(self.apply_filters)
        self.status_filter.currentIndexChanged.connect(self.apply_filters)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.focus_search)

        self.first_steps = QFrame(objectName="firstSteps")
        first_steps_layout = QVBoxLayout(self.first_steps)
        first_steps_layout.setContentsMargins(10, 6, 10, 6)
        first_steps_layout.setSpacing(3)
        self.first_steps_title = label("", "guideTitle")
        self.first_steps_copy = label("", "guideCopy")
        first_steps_layout.addWidget(self.first_steps_title)
        first_steps_layout.addWidget(self.first_steps_copy)
        board_layout.addWidget(self.first_steps)
        self.trip_overview = QFrame(objectName="panel")
        trip_layout = QVBoxLayout(self.trip_overview)
        trip_layout.setContentsMargins(10, 6, 10, 6)
        trip_header = QHBoxLayout()
        self.trip_heading = label("差旅行程", "sectionTitle")
        self.trip_heading.setWordWrap(False)
        self.trip_heading.setToolTip("一个批次可以包含多个差旅行程。")
        trip_header.addWidget(self.trip_heading)
        trip_header.addStretch()
        self.edit_overview_trip_button = button("编辑所选行程", self.edit_overview_trip)
        trip_header.addWidget(self.edit_overview_trip_button)
        self.new_trip_button = button("新建行程", self.create_trip)
        trip_header.addWidget(self.new_trip_button)
        trip_layout.addLayout(trip_header)
        self.trip_list = QTreeWidget(objectName="trips")
        self.trip_list.setAccessibleName("本批次差旅行程")
        self.trip_list.setHeaderLabels(["行程", "起止日期", "项目", "已计入"])
        self.trip_list.setRootIsDecorated(False)
        self.trip_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.trip_list.setUniformRowHeights(True)
        self.trip_list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3):
            self.trip_list.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.trip_list.itemSelectionChanged.connect(lambda: self.edit_overview_trip_button.setEnabled(bool(self.trip_list.selectedItems())))
        self.trip_list.itemActivated.connect(lambda *_: self.edit_overview_trip())
        trip_layout.addWidget(self.trip_list)
        board_layout.addWidget(self.trip_overview)
        self.status_icons = {
            "included": status_icon("√", "#115c3b"),
            "pending": status_icon("?", "#754700"),
            "unassigned": status_icon("·", "#42566e"),
            "archived": status_icon("—", "#42566e"),
        }
        columns = QHBoxLayout()
        for category in CATEGORIES:
            frame = QFrame(objectName="panel")
            lane_layout = QVBoxLayout(frame)
            lane_layout.setContentsMargins(9, 9, 9, 6)
            lane_layout.addWidget(label(category, "heading"))
            heading = label("", "laneTotal")
            heading.setToolTip("本分类已确认计入的金额，筛选不改变合计")
            lane_layout.addWidget(heading)
            lane = Lane(category)
            lane.currentItemChanged.connect(partial(self.pick_item, category))
            lane.itemSelectionChanged.connect(self.update_expense_actions)
            lane.delete_requested.connect(self.remove_selected)
            lane.dropped_files.connect(self.import_files)
            lane.dropped_items.connect(self.move_items)
            lane_layout.addWidget(lane)
            add_files = button("添加附件", partial(self.pick_files, category), large=True)
            add_files.setObjectName("addAttachment")
            add_files.setAccessibleName(f"添加{category}附件")
            add_files.setToolTip(f"导入为{category}的待整理附件")
            add_folder = button("导入文件夹", partial(self.pick_folder, category))
            add_folder.setAccessibleName(f"向{category}导入文件夹")
            add_folder.setToolTip("递归导入 PDF、JPG、JPEG、PNG，保留原文件")
            self.import_buttons.append(add_files)
            self.folder_import_buttons.append(add_folder)
            import_actions = QHBoxLayout()
            import_actions.setSpacing(4)
            import_actions.addWidget(add_files, 1)
            import_actions.addWidget(add_folder, 1)
            lane_layout.addLayout(import_actions)
            columns.addWidget(frame, 1)
            self.lanes[category] = lane
            self.lane_labels[category] = heading
        board_layout.addLayout(columns, 1)

        actions = QHBoxLayout()
        self.selection_hint = label("", "muted")
        board_layout.addWidget(self.selection_hint)
        self.new_expense_button = button("新建报销项目", self.new_expense, large=True)
        self.new_expense_button.setObjectName("newExpense")
        self.join_expense_button = button("加入已有项目", partial(self.group_selected, existing=True), large=True)
        self.smart_group_button = button("智能归组", self.open_smart_grouping, large=True)
        self.batch_confirm_button = button("批量确认并计入", self.confirm_pending_expenses)
        self.batch_confirm_button.setToolTip("确认所选的待核对项目，并列出未能计入的原因")
        actions.addWidget(self.new_expense_button)
        actions.addWidget(self.join_expense_button)
        actions.addWidget(self.smart_group_button)
        actions.addWidget(self.batch_confirm_button)
        actions.addStretch()
        self.delete_button = button("删除所选", self.remove_selected)
        self.delete_button.setToolTip("删除选中的项目或附件（Del）；删除项目会保留附件")
        actions.addWidget(self.delete_button)
        board_layout.addLayout(actions)
        split.addWidget(board)

        inspector = QFrame(objectName="panel")
        inspector.setMinimumWidth(345)
        inspector_layout = QVBoxLayout(inspector)
        context = QHBoxLayout()
        self.detail_title = label("报销详情", "heading")
        self.detail_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail_status = label("", "detailStatus")
        self.detail_status.setWordWrap(False)
        context.addWidget(self.detail_title, 1)
        context.addWidget(self.detail_status)
        self.add_current_project_attachment = button("向当前项目补件", self.pick_current_project_files)
        context.addWidget(self.add_current_project_attachment)
        inspector_layout.addLayout(context)
        self.detail_tabs = QTabWidget(objectName="details")
        self.detail_tabs.setMinimumHeight(150)
        self.detail_tabs.setAccessibleName("报销详情")
        self.project_scroll, self.project_form = detail_form()
        self.attachment_scroll, self.attachment_layout = detail_form()
        self.detail_tabs.addTab(self.project_scroll, "项目")
        self.detail_tabs.addTab(self.attachment_scroll, "附件")
        self.project_file_jump = button("拟导出文件名", self.show_project_file_preview)
        self.project_file_jump.setObjectName("exportNameJump")
        self.detail_tabs.setCornerWidget(self.project_file_jump)
        self.preview = Preview()
        self.preview_dialog = None
        self.preview_panel = QWidget()
        preview_layout = QVBoxLayout(self.preview_panel)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        rule = QFrame(objectName="previewRule")
        rule.setFrameShape(QFrame.Shape.HLine)
        preview_layout.addWidget(rule)
        zoom = QHBoxLayout()
        preview_title = label("预览", "muted")
        preview_title.setWordWrap(False)
        zoom.addWidget(preview_title)
        self.zoom_out = button("−", lambda: self.preview.change_zoom(0.8))
        self.zoom_in = button("＋", lambda: self.preview.change_zoom(1.25))
        self.zoom_out.setAccessibleName("缩小预览")
        self.zoom_in.setAccessibleName("放大预览")
        self.zoom_fit = button("适应宽度", lambda: self.preview.set_zoom(None))
        self.zoom_fit.setToolTip("缩放到预览区域的宽度")
        self.zoom_actual = button("100%", lambda: self.preview.set_zoom(1.0))
        self.zoom_actual.setToolTip("当前缩放比例；点击恢复为 100%")
        self.zoom_actual.setAccessibleName("当前缩放比例，点击恢复百分之百")
        self.zoom_actual.setFixedWidth(48)
        for control in (self.zoom_out, self.zoom_in):
            control.setFixedWidth(28)
        self.zoom_label = self.zoom_actual
        self.preview_expand = button("放大查看", self.toggle_preview)
        for control in (self.zoom_out, self.zoom_in, self.zoom_fit, self.zoom_actual):
            zoom.addWidget(control)
        zoom.addStretch(1)
        zoom.addWidget(self.preview_expand)
        preview_layout.addLayout(zoom)
        text_controls = QHBoxLayout()
        self.preview_text_toggle = QPushButton("文字选择", objectName="previewTextMode")
        self.preview_text_toggle.setCheckable(True)
        self.preview_text_toggle.setToolTip("选择并复制 PDF 或图片中的文字")
        self.preview_text_toggle.toggled.connect(self.set_preview_text_mode)
        self.preview_copy = button("复制文字", self.copy_preview_text)
        self.preview_copy.setEnabled(False)
        self.preview_ocr = button("OCR 识别本页", self.switch_preview_text_source)
        self.preview_ocr.hide()
        self.preview_text_status = label("", "muted")
        self.preview_text_status.setWordWrap(False)
        self.preview_text_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text_controls.addWidget(self.preview_text_toggle)
        text_controls.addWidget(self.preview_copy)
        text_controls.addWidget(self.preview_ocr)
        text_controls.addWidget(self.preview_text_status, 1)
        preview_layout.addLayout(text_controls)
        preview_layout.addWidget(self.preview, 1)
        self.preview.zoom_changed.connect(self.update_zoom_controls)
        self.preview.detail_requested.connect(self.load_preview_detail)
        self.preview.expand_requested.connect(self.toggle_preview)
        self.preview.selection_changed.connect(self.preview_copy.setEnabled)
        copy_shortcut = QShortcut(QKeySequence.StandardKey.Copy, self.preview.image)
        copy_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        copy_shortcut.activated.connect(self.copy_preview_text)
        self.preview_label = label("", "muted")
        self.previous = button("上一页", lambda: self.change_page(-1))
        self.next_page = button("下一页", lambda: self.change_page(1))
        self.page_navigation = QWidget()
        navigation = QHBoxLayout(self.page_navigation)
        navigation.setContentsMargins(0, 0, 0, 0)
        navigation.addWidget(self.previous)
        navigation.addWidget(self.preview_label, 1)
        navigation.addWidget(self.next_page)
        preview_layout.addWidget(self.page_navigation)
        self.details_split = QSplitter(Qt.Orientation.Vertical)
        self.details_split.setChildrenCollapsible(False)
        self.details_split.setHandleWidth(8)
        self.form_panel = QFrame(objectName="projectEditor")
        form_layout = QVBoxLayout(self.form_panel)
        form_layout.setContentsMargins(5, 5, 5, 5)
        self.entry_hint = label("在这里填写项目信息，保存后完成新建。", "entryHint")
        form_layout.addWidget(self.entry_hint)
        form_layout.addWidget(self.detail_tabs, 1)
        self.action_panel = QWidget()
        self.detail_actions = QHBoxLayout(self.action_panel)
        self.detail_actions.setContentsMargins(0, 4, 0, 0)
        form_layout.addWidget(self.action_panel)
        self.details_split.addWidget(self.form_panel)
        self.details_split.addWidget(self.preview_panel)
        self.details_split.handle(1).setToolTip("拖动调整预览区域高度")
        self.details_split.setSizes([350, 210])
        self.details_split.setStretchFactor(0, 3)
        self.details_split.setStretchFactor(1, 2)
        inspector_layout.addWidget(self.details_split, 1)
        split.addWidget(inspector)
        split.setSizes([710, 430])
        self.import_summary = label("", "muted")
        self.import_summary.setWordWrap(False)
        self.statusBar().addPermanentWidget(self.import_summary)
        self.import_summary.hide()
        self.statusBar().showMessage("材料保存在本机  ·  导出生成副本")
        self.reload_batches()

    def build_welcome_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(14)
        layout.addStretch(1)

        hero = QFrame(objectName="welcomeHero")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(30, 28, 30, 28)
        hero_layout.setSpacing(28)
        intro = QVBoxLayout()
        intro.setSpacing(12)
        intro.addStretch(1)
        intro.addWidget(label("从附件到报销包", "welcomeTitle"))
        intro.addWidget(label(
            "把发票、行程单和支付记录按每笔支出归到一起，核对金额后，导出 Excel 清单和整理好的附件。",
            "welcomeCopy",
        ))
        intro.addSpacing(6)
        self.welcome_start = button("新建第一个批次", self.edit_batch)
        self.welcome_start.setObjectName("welcomeStart")
        intro.addWidget(self.welcome_start, alignment=Qt.AlignmentFlag.AlignLeft)
        intro.addStretch(1)
        hero_layout.addLayout(intro, 5)

        example = QFrame(objectName="panel")
        example_layout = QVBoxLayout(example)
        example_layout.setContentsMargins(18, 16, 18, 16)
        example_layout.setSpacing(8)
        example_layout.addWidget(label("报销项目示例", "muted"))
        example_layout.addWidget(label("打车去会场", "exampleTitle"))
        example_layout.addWidget(label("附件：打车发票、对应行程单"))
        example_layout.addSpacing(4)
        total = QHBoxLayout()
        total.addWidget(label("申报金额", "exampleTotal"))
        total.addStretch(1)
        amount = label("¥68.00", "exampleAmount")
        amount.setWordWrap(False)
        total.addWidget(amount)
        example_layout.addLayout(total)
        example_layout.addWidget(label("发票和对应行程单只计一次。", "muted"))
        hero_layout.addWidget(example, 4)
        layout.addWidget(hero)

        steps = QHBoxLayout()
        steps.setSpacing(12)
        for title, description in (
            ("1  新建批次", "同一次要交的材料放在同一个批次。"),
            ("2  按支出整理", "一笔支出建一个报销项目，同一笔的附件放在一起。"),
            ("3  核对并导出", "确认金额后计入合计，预检通过后可导出。"),
        ):
            card = QFrame(objectName="panel")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 12, 14, 12)
            card_layout.setSpacing(5)
            card_layout.addWidget(label(title, "heading"))
            card_layout.addWidget(label(description, "muted"))
            card_layout.addStretch(1)
            steps.addWidget(card, 1)
        layout.addLayout(steps)
        layout.addStretch(2)
        return page

    def notify(self, text):
        self.statusBar().showMessage(text, 7000)

    def warn(self, text):
        QMessageBox.warning(self, "报销整理", str(text))

    def show_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("使用说明")
        dialog.resize(670, 550)
        layout = QVBoxLayout(dialog)
        guide = QTextBrowser()
        guide.setAccessibleName("报销使用说明")
        guide.document().setDocumentMargin(14)
        guide.setHtml("""
            <h2 style="margin-top:0; color:#123f81">新手 3 分钟上手</h2>
            <p><b>一个报销项目 = 一笔支出。</b>同一趟打车的发票和行程单、同一笔采购的发票、订单和付款截图，
            都放在同一个项目里，金额只计一次。</p>

            <p><b>1. 建批次并导入</b><br>
            点<b>「新建批次」</b>，再点<b>「导入文件夹」</b>，或将整个文件夹、若干 PDF 和图片拖到分类栏空白处。
            常规导入进入待整理区。要给已有项目补件，请明确拖到项目卡片或点<b>「向当前项目补件」</b>。</p>

            <p><b>2. 一键智能归组</b><br>
            等识别完成后点<b>「智能归组」</b>。软件会尝试把同笔发票与行程单或支付记录配对，预填可识别的乘车日、金额和类型。
            若提示「疑似与已有合并件重复」，核对后可勾选一并清理。
            <b style="color:#c62828">清理只移出本批次工作副本，磁盘原件会保留。</b></p>

            <p><b>3. 核对并确认</b><br>
            检查右侧事项、日期、申报金额和<b>「拟导出文件名」</b>，差旅项目还要选行程。
            点<b>「确认并计入」</b>后会跳到当前视图的下一笔待核对，也可同栏 Ctrl 多选后点<b>「批量确认并计入」</b>。<br>
            <b style="color:#c62828">金额和日期请逐笔对照原件，核对后再确认。未确认项目不计入合计。</b></p>

            <p><b>4. 预览并导出</b><br>
            点<b>「预览并导出」</b>，先处理预检问题。勾选合并后，成对的打车 PDF 会按发票在前、行程单在后的顺序合并。
            导出完成点<b>「打开导出位置」</b>，从《报销汇总.xlsx》的<b>「附件索引」</b>点击路径，可查看对应原件。</p>

            <h3 style="color:#123f81">必看提醒</h3>
            <p><b style="color:#c62828">运行前先完整解压 ZIP，再双击「课题组报销整理.exe」。</b><br>
            <b style="color:#c62828">同笔发票附带的付款截图、订单、情况说明可设为「补充材料（不计金额）」。
            大额发票按张提示补核验。</b></p>

            <p><b>快捷键</b>　F1 使用说明 · Ctrl+F 搜索 · Ctrl 单击多选 · Del 删除所选 · 双击大图 · Esc 退出大图</p>
        """)
        layout.addWidget(guide, 1)
        close = QDialogButtonBox()
        close.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def focus_search(self):
        if self.batch_id is not None:
            self.search.setFocus()
            self.search.selectAll()

    def clear_filters(self):
        self.search.blockSignals(True)
        self.status_filter.blockSignals(True)
        self.search.clear()
        self.status_filter.setCurrentIndex(0)
        self.search.blockSignals(False)
        self.status_filter.blockSignals(False)
        self.apply_filters()

    def apply_filters(self):
        """Filter whole projects, keeping their attachments and editor drafts intact."""
        query = self.search.text().strip().casefold()
        status = self.status_filter.currentData()
        filtered = bool(query or status != "all")
        self.clear_filter_button.setVisible(filtered)
        expenses = {item.id: item for item in self.snapshot.expenses} if self.snapshot else {}
        trips = {item.id: item.name for item in self.snapshot.trips} if self.snapshot else {}
        for lane in self.lanes.values():
            visible = 0
            lane.blockSignals(True)
            for index in range(lane.topLevelItemCount()):
                row = lane.topLevelItem(index)
                kind, item_id = row.data(0, KEY)
                record = expenses.get(item_id) if kind == "expense" else None
                text = row.text(0)
                if record:
                    text += f" {record.date} {record.notes} {trips.get(record.trip_id, '')}"
                children = [row.child(i) for i in range(row.childCount())]
                child_match = bool(query) and any(query in child.text(0).casefold() for child in children)
                matches_text = not query or query in text.casefold() or child_match
                matches_status = status == "all" or row.data(0, KEY + 1) == status
                shown = matches_text and matches_status
                row.setHidden(not shown)
                if not shown:
                    for item in (row, *children):
                        item.setSelected(False)
                elif child_match:
                    row.setExpanded(True)
                visible += shown
            lane.blockSignals(False)
            if visible:
                message = ""
            elif filtered:
                message = "没有匹配的项目或附件\n试试其他关键词或清除筛选"
            elif self.batch_id is None:
                message = "新建批次后\n在这里添加附件"
            else:
                message = "拖入凭证或文件夹\n也可点下方「添加附件」"
            lane.show_empty_message(message)
        self.update_expense_actions()

    def run_job(self, action, success, failure, *, priority=0):
        job = Job(action)
        self.jobs.add(job)

        def done(callback, value):
            self.jobs.discard(job)
            if not self.stopping:
                callback(value)

        job.signals.succeeded.connect(partial(done, success), Qt.ConnectionType.QueuedConnection)
        job.signals.failed.connect(partial(done, failure), Qt.ConnectionType.QueuedConnection)
        self.pool.start(job, priority)

    def closeEvent(self, event):
        self.stopping = True
        self.group_resume_timer.stop()
        if self.preview_dialog is not None:
            self.preview_dialog.reject()
        self.pool.clear()
        self.pool.waitForDone()
        super().closeEvent(event)

    def reload_batches(self, select=None):
        self.batch_picker.blockSignals(True)
        self.batch_picker.clear()
        for batch in self.store.list_batches():
            self.batch_picker.addItem(f"{batch.date}  ·  {batch.person}  ·  {batch.unit}", batch.id)
        index = self.batch_picker.findData(select or self.batch_id)
        if self.batch_picker.count():
            self.batch_picker.setCurrentIndex(max(0, index))
        self.batch_picker.blockSignals(False)
        self.choose_batch()

    def choose_batch(self):
        previous_batch = self.batch_id
        self.batch_id = self.batch_picker.currentData()
        if self.batch_id != previous_batch:
            self.grouping_wait_batch = None
            self.group_resume_timer.stop()
            self.import_summary.hide()
        self.batch_picker.setToolTip(self.batch_picker.currentText())
        self.selected = None
        self.clear_new_expense()
        self.clear_filters()
        self.refresh()
        has_batch = self.batch_id is not None
        self.batch_controls.setVisible(has_batch)
        self.pages.setCurrentWidget(self.workbench_page if has_batch else self.welcome_page)
        if not has_batch:
            self.welcome_start.setFocus()
        elif previous_batch is None and not (self.snapshot.expenses or self.snapshot.attachments):
            self.import_buttons[0].setFocus()

    def need_batch(self):
        if self.batch_id is None:
            self.warn("请先新建一个报销批次。")
            return False
        return True

    def edit_batch(self, existing=False):
        batch = self.snapshot.batch if existing and self.snapshot else None
        if existing and batch is None:
            self.need_batch()
            return
        person = edit(batch.person if batch else "")
        unit = edit(batch.unit if batch else "")
        day = DateField(batch.date if batch else date.today().isoformat())
        dialog = form_dialog(self, "编辑批次" if batch else "新建批次", [("报销人", person), ("报销单位", unit), ("提交日期", day)])
        while dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                fields = dict(person=person.text(), unit=unit.text(), date=day.text())
                saved = self.store.update_batch(batch.id, **fields) if batch else self.store.create_batch(**fields)
            except (ValueError, OSError) as error:
                self.warn(error)
                continue
            self.reload_batches(saved.id)
            return

    def delete_batch(self):
        if self.snapshot is None:
            return
        snapshot = self.store.snapshot(self.batch_id)
        batch = snapshot.batch
        message = (
            f"确认删除以下批次？\n{batch.date} · {batch.person} · {batch.unit}\n\n"
            f"将删除 {len(snapshot.trips)} 个行程、{len(snapshot.expenses)} 个项目和 "
            f"{len(snapshot.attachments)} 份附件记录，并清理本批次独占的附件副本。\n\n"
            "此操作无法撤销。原始文件、已导出的报销包和其他批次不受影响。"
        )
        dialog = QMessageBox(QMessageBox.Icon.Warning, "删除批次", message, parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        confirm = dialog.addButton("删除批次", QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is not confirm:
            return
        try:
            self.store.delete_batch(batch.id)
        except (ValueError, OSError, DatabaseError) as error:
            self.warn(error)
            return
        for item in snapshot.attachments:
            self.ocr_jobs.pop(item.id, None)
        self.reload_batches()
        self.notify(f"已删除 {batch.person} · {batch.date} 批次。")

    def manage_trips(self, *, trip_id=None):
        if not self.need_batch():
            return
        if trip_id is None:
            selected = self.trip_list.selectedItems()
            if not selected:
                return self.create_trip()
            trip_id = selected[0].data(0, KEY)
        trip = next((item for item in self.snapshot.trips if item.id == trip_id), None)
        if trip is not None and self.edit_trip(trip):
            self.reload_trip_data()

    def create_trip(self):
        if not self.need_batch():
            return
        created = self.edit_trip()
        if created:
            self.reload_trip_data()
            return created

    def edit_overview_trip(self):
        selected = self.trip_list.selectedItems()
        if selected:
            self.manage_trips(trip_id=selected[0].data(0, KEY))

    def reload_trip_data(self):
        # Updating a trip must not rebuild the active project/attachment form.
        self.refresh(update_details=False)
        if self.trip_field_refresh:
            self.trip_field_refresh()
        if self.update_export_preview:
            self.update_export_preview()
        self.notify("行程已保存，关联项目和附件保持不变。")

    def refresh_trip_overview(self):
        selected = self.trip_list.currentItem()
        selected_id = selected.data(0, KEY) if selected else None
        trips = self.snapshot.trips if self.snapshot else ()
        if selected_id is None and trips:
            selected_id = trips[0].id
        self.trip_list.blockSignals(True)
        self.trip_list.clear()
        self.trip_heading.setText(f"差旅行程 · {len(trips)} 个" if trips else "差旅行程")
        for trip in trips:
            projects = [e for e in self.snapshot.expenses if e.trip_id == trip.id]
            total = sum(e.amount_cents or 0 for e in projects if e.status == "included")
            row = QTreeWidgetItem(self.trip_list, [trip.name, f"{trip.start_date} 至 {trip.end_date}", str(len(projects)), f"¥{money(total)}"])
            row.setData(0, KEY, trip.id)
            row.setToolTip(0, f"{trip.name}\n双击编辑名称和日期，不会新建行程")
            if selected_id == trip.id or len(trips) == 1:
                self.trip_list.setCurrentItem(row)
        self.trip_list.blockSignals(False)
        self.trip_list.setVisible(bool(trips))
        self.trip_list.setFixedHeight(30 + min(len(trips), 3) * 30)
        self.trip_overview.setVisible(self.batch_id is not None)
        self.new_trip_button.setEnabled(self.batch_id is not None)
        self.edit_overview_trip_button.setEnabled(bool(self.trip_list.selectedItems()))

    def trip_field(self, current_id, day=None):
        """A visible trip selector with in-place editing and live date feedback."""
        card = QFrame(objectName="tripCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(8, 6, 8, 6)
        heading = QHBoxLayout()
        heading.addWidget(label("所属行程", "sectionTitle"))
        combo = choices([])
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setAccessibleName("所属差旅行程")
        heading.addWidget(combo, 1)
        edit_current = button("编辑", lambda: self.manage_trips(trip_id=combo.currentData()))
        edit_current.setToolTip("修改当前行程的名称和起止日期")

        def add():
            created = self.create_trip()
            if created:
                combo.setCurrentIndex(combo.findData(created.id))

        heading.addWidget(edit_current)
        heading.addWidget(button("新建", add))
        layout.addLayout(heading)
        note = label("", "muted")
        layout.addWidget(note)

        def update_note():
            trip = next((t for t in self.snapshot.trips if t.id == combo.currentData()), None)
            edit_current.setEnabled(trip is not None)
            outside = False
            if trip:
                text = f"{trip.start_date} 至 {trip.end_date}"
                day_value = QDate.fromString(day.text(), Qt.DateFormat.ISODate) if day else QDate()
                if day_value.isValid() and not trip.start_date <= day_value.toString(Qt.DateFormat.ISODate) <= trip.end_date:
                    text += "\n项目日期超出行程，请编辑行程或核对项目日期。"
                    outside = True
            else:
                text = "请选择这笔支出所属的行程。" if day else "选中行程后，附件随该行程导出，不计金额。"
            note.setText(text)
            note.setStyleSheet("color: #956000;" if outside else "")

        def reload():
            value = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("请选择行程", None)
            for trip in self.snapshot.trips:
                combo.addItem(trip.name, trip.id)
            combo.setCurrentIndex(max(0, combo.findData(value)))
            combo.blockSignals(False)
            update_note()

        self.trip_field_refresh = reload
        reload()
        combo.setCurrentIndex(max(0, combo.findData(current_id)))
        combo.currentIndexChanged.connect(update_note)
        if day:
            day.entry.textChanged.connect(update_note)
        update_note()
        return card, combo

    def edit_trip(self, trip=None):
        name = edit(trip.name if trip else "")
        start = DateField(trip.start_date if trip else "")
        end = DateField(trip.end_date if trip else "")
        dialog = form_dialog(self, "编辑行程" if trip else "新建行程", [("行程简称", name), ("出发日期", start), ("返回日期", end)])
        while dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                fields = dict(name=name.text(), start_date=start.text(), end_date=end.text())
                if trip:
                    return self.store.update_trip(trip.id, **fields)
                return self.store.create_trip(self.batch_id, **fields)
            except (ValueError, OSError) as error:
                self.warn(error)

    def edit_settings(self):
        threshold = edit(money(self.threshold()), "留空关闭提示")
        dialog = form_dialog(self, "补件提示设置", [("发票核验提示门槛（元）", threshold)])
        while dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                value = parse_cents(threshold.text())
            except ValueError as error:
                self.warn(error)
                continue
            self.store.set_setting("receipt_threshold_cents", "" if value is None else str(value))
            return

    def threshold(self):
        value = self.store.get_setting("receipt_threshold_cents")
        return int(value) if value else None

    def refresh(self, select=None, *, update_details=True, attachment_id=None):
        self.snapshot = self.store.snapshot(self.batch_id) if self.batch_id is not None else None
        self.refresh_trip_overview()
        self.selected = select if select is not None else self.selected
        expenses = self.snapshot.expenses if self.snapshot else ()
        attachments = self.snapshot.attachments if self.snapshot else ()
        grouped = {}
        for item in attachments:
            if item.expense_id is not None:
                grouped.setdefault(item.expense_id, []).append(item)
        expanded = {
            tuple(row.data(0, KEY))
            for lane in self.lanes.values()
            for index in range(lane.topLevelItemCount())
            if (row := lane.topLevelItem(index)).isExpanded()
        }
        trips = {trip.id: trip.name for trip in self.snapshot.trips} if self.snapshot else {}
        pending = sum(expense.status == "pending" for expense in expenses)
        ungrouped = sum(item.expense_id is None and item.trip_id is None for item in attachments)
        total = sum(item.amount_cents or 0 for item in expenses if item.status == "included")
        self.summary.setText(f"¥{money(total)}")
        if self.snapshot is not None and not expenses and not attachments:
            progress = "本批次还没有材料"
        else:
            progress = f"待整理附件 {ungrouped} 份  ·  待核对项目 {pending} 笔"
        self.progress_label.setText(progress)
        self.progress_label.setToolTip("待整理附件：尚未归入项目或行程。待核对项目：保存后尚未确认，暂不计入合计。")
        if ungrouped:
            self.first_steps_title.setText("将同一笔支出的附件归入一个报销项目")
            self.first_steps_copy.setText("点「智能归组」查看建议，也可在看板 Ctrl 多选附件后手动建项目。")
        else:
            self.first_steps_title.setText("先添加附件，再按支出建项目")
            self.first_steps_copy.setText("点「添加附件」或「导入文件夹」，也可把凭证或文件夹拖到对应分类。")
        self.export_button.setEnabled(bool(expenses or attachments))
        set_style_property(self.export_button, "waitingForFirstProject", bool(ungrouped and not expenses))
        self.edit_batch_action.setEnabled(self.batch_id is not None)
        self.delete_batch_action.setEnabled(self.batch_id is not None)
        self.trips_action.setEnabled(self.batch_id is not None)
        self.recognize_batch_action.setEnabled(bool(attachments))
        self.batch_picker.setEnabled(self.batch_id is not None)
        for control in (*self.import_buttons, *self.folder_import_buttons):
            control.setEnabled(self.batch_id is not None)
        active = False
        for category, lane in self.lanes.items():
            lane.blockSignals(True)
            lane.clear()
            rows = {}
            records = [expense for expense in expenses if expense.category == category]
            subtotal = sum(expense.amount_cents or 0 for expense in records if expense.status == "included")
            self.lane_labels[category].setText(f"¥{money(subtotal)}")
            for expense in records:
                items = grouped.get(expense.id, ())
                trip_name = f"  ·  {trips[expense.trip_id]}" if expense.trip_id in trips else ""
                status = PROJECT_STATUS_LABELS[expense.status]
                amount = f"¥{money(expense.amount_cents)}" if expense.amount_cents is not None else "金额待填"
                text = f"{expense.title or '未命名项目'}\n{amount}  ·  {status}\n{len(items)} 份附件{trip_name}"
                key = ("expense", expense.id)
                parent = rows[key] = self.add_row(lane, text, key, expense.status)
                for item in items:
                    detail = " · ".join(value for value in (item.kind, money(item.amount_cents)) if value)
                    text = f"{item.original_name}\n{detail}" if detail else item.original_name
                    child_key = ("attachment", item.id)
                    rows[child_key] = self.add_row(parent, text, child_key, expense.status)
                parent.setExpanded(key in expanded)
            for item in attachments:
                if item.category == category and item.expense_id is None:
                    suffix = "待整理附件" if item.trip_id is None else f"随行程导出 · {trips.get(item.trip_id, '')}"
                    key = ("attachment", item.id)
                    status = "unassigned" if item.trip_id is None else "archived"
                    rows[key] = self.add_row(lane, f"{item.original_name}\n{suffix}", key, status)
            current = rows.get(self.selected)
            if current is not None:
                if current.parent() is not None:
                    current.parent().setExpanded(True)
                lane.setCurrentItem(current)
                self.category = category
                active = True
            lane.blockSignals(False)
            lane.viewport().update()
        if not active:
            self.selected = None
        self.apply_filters()
        if update_details:
            self.refresh_details(attachment_id)

    def add_row(self, parent, text, key, status):
        item = QTreeWidgetItem(parent, [text])
        item.setData(0, KEY, key)
        item.setData(0, KEY + 1, status)
        item.setIcon(0, self.status_icons[status])
        item.setToolTip(0, text)
        if key[0] == "expense":
            font = item.font(0)
            font.setWeight(QFont.Weight.DemiBold)
            item.setFont(0, font)
        return item

    def pick_item(self, category, current, previous):
        if current is None:
            return
        self.clear_new_expense()
        self.category = category
        for name, lane in self.lanes.items():
            if name != category:
                lane.blockSignals(True)
                lane.clearSelection()
                lane.setCurrentItem(None)
                lane.blockSignals(False)
                lane.viewport().update()
        self.selected = tuple(current.data(0, KEY))
        self.update_expense_actions()
        self.pick_details()

    def expense(self, expense_id):
        return next((item for item in self.snapshot.expenses if item.id == expense_id), None)

    def pick_files(self, category, *, target=None):
        if not self.need_batch():
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择附件", "", "报销附件 (*.pdf *.jpg *.jpeg *.png)")
        if paths:
            self.import_files(category, [Path(path) for path in paths], target)

    def pick_folder(self, category):
        if not self.need_batch():
            return
        folder = QFileDialog.getExistingDirectory(self, "选择凭证文件夹")
        if folder:
            self.import_files(category, [Path(folder)])

    def pick_current_project_files(self):
        expense = self.expense(self.inspected_project_id) if self.inspected_project_id is not None else None
        if expense is not None:
            self.pick_files(expense.category, target=("expense", expense.id))

    def import_files(self, category, paths, target=None):
        if not paths or not self.need_batch():
            return
        expense_id = self.target_expense_id(target)
        scan = scan_import_paths(paths, category)
        added, duplicates = [], []
        failures = [f"{path.name}：{error}" for path, error in scan.failures]
        for candidate in scan.files:
            path = candidate.path
            try:
                item, created = self.store.import_file(self.batch_id, candidate.category, path, expense_id)
            except (ValueError, OSError, DatabaseError) as error:
                failures.append(f"{path.name}：{error}")
                continue
            if created:
                added.append(item)
            else:
                duplicates.append(f"{path.name}（已导入为 {item.original_name}）"
                                  if path.name != item.original_name else path.name)
        if added:
            self.clear_new_expense()
            self.clear_filters()
            self.refresh(("attachment", added[0].id))
            self.lanes[added[0].category].setFocus()
            for item in added:
                self.queue_ocr(item)
        summary = f"已导入 {len(added)} 份凭证，跳过 {len(duplicates)} 份重复文件 / {scan.skipped_non_vouchers} 份非凭证文件"
        if scan.has_directories or scan.skipped_non_vouchers:
            self.import_summary.setText(summary)
            self.import_summary.show()
        else:
            self.import_summary.hide()
            self.notify(summary)
        if duplicates and not scan.has_directories:
            entries = "\n".join(f"· {name}" for name in dict.fromkeys(duplicates))
            dialog = QMessageBox(QMessageBox.Icon.Information, "重复附件",
                                 f"本批次已包含以下附件：\n{entries}", parent=self)
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dismiss = dialog.addButton("知道了", QMessageBox.ButtonRole.AcceptRole)
            dialog.setDefaultButton(dismiss)
            dialog.setEscapeButton(dismiss)
            dialog.exec()
        if failures:
            self.warn("部分附件无法导入。\n" + "\n".join(failures))

    def target_expense_id(self, target):
        if target is None or self.snapshot is None:
            return None
        kind, item_id = target
        if kind == "expense":
            return item_id
        return next((item.expense_id for item in self.snapshot.attachments if item.id == item_id), None)

    def selected_keys(self):
        return [tuple(item.data(0, KEY)) for item in self.lanes[self.category].selectedItems()
                if not item.isHidden() and (item.parent() is None or not item.parent().isHidden())]

    def visible_pending_expense_ids(self):
        ids = []
        for lane in self.lanes.values():
            for index in range(lane.topLevelItemCount()):
                row = lane.topLevelItem(index)
                kind, item_id = row.data(0, KEY)
                if kind == "expense" and not row.isHidden() and row.data(0, KEY + 1) == "pending":
                    ids.append(item_id)
        return ids

    def select_after_confirmation(self, saved, attachment_id):
        remaining = self.visible_pending_expense_ids()
        if saved.id in remaining:
            position = remaining.index(saved.id)
            remaining = remaining[position + 1:] + remaining[:position]
        if remaining:
            self.refresh(("expense", remaining[0]))
            lane = self.lanes[self.category]
            lane.scrollToItem(lane.currentItem())
            self.notify(f"已确认「{saved.title}」，已切换至下一笔待核对（剩余 {len(remaining)} 笔）")
        else:
            self.refresh(("expense", saved.id), attachment_id=attachment_id)
            scope = "当前视图的" if any(item.status == "pending" for item in self.snapshot.expenses) else ""
            self.notify(f"{scope}待核对项目已全部确认，可点击「预览并导出」。")

    def confirm_pending_expenses(self):
        selected = {item_id for kind, item_id in self.selected_keys() if kind == "expense"}
        if not selected or self.snapshot is None or self.new_expense_draft is not None:
            return
        records = {item.id: item for item in self.snapshot.expenses}
        confirmed, skipped = [], []
        for item_id in self.visible_pending_expense_ids():
            if item_id not in selected:
                continue
            try:
                vouchers, fields = {}, {"status": "included"}
                if item_id == self.inspected_project_id and self.capture_expense_fields:
                    vouchers, fields = self.capture_expense_fields("included")
                self.store.save_expense_with_vouchers(item_id, vouchers, pending_ocr_ids=self.ocr_jobs.keys(), **fields)
            except (ValueError, OSError, DatabaseError) as error:
                skipped.append((records[item_id], str(error)))
            else:
                confirmed.append(item_id)

        if confirmed:
            if self.inspected_project_id in confirmed:
                target = skipped[0][0].id if skipped else self.inspected_project_id
                self.refresh(("expense", target))
            else:
                # Keep the open editor intact if its project still needs attention.
                self.refresh(update_details=False)
        if confirmed or skipped:
            self.show_batch_confirmation_report(len(confirmed), skipped)

    def show_batch_confirmation_report(self, confirmed, skipped):
        summary = f"已确认并计入 {confirmed} 笔，跳过 {len(skipped)} 笔。"
        self.notify(summary)
        if not skipped:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("批量确认结果")
        dialog.resize(560, 320)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label(summary, "heading"))
        reasons = QListWidget()
        reasons.setAccessibleName("跳过的项目与原因")
        reasons.setWordWrap(True)
        reasons.setTextElideMode(Qt.TextElideMode.ElideNone)
        for expense, reason in skipped:
            title = expense.title or "未命名项目"
            date_label = f"（{expense.date}）" if expense.date else ""
            message = f"「{title}」{date_label} · {reason}"
            row = QListWidgetItem(message)
            row.setToolTip(message)
            reasons.addItem(row)
        layout.addWidget(reasons)
        close = QDialogButtonBox()
        close.addButton("关闭", QDialogButtonBox.ButtonRole.AcceptRole)
        close.accepted.connect(dialog.accept)
        layout.addWidget(close)
        dialog.exec()
        dialog.deleteLater()

    def new_expense(self):
        if not self.need_batch():
            return
        items = self.selected_unassigned_materials()
        if items:
            self.start_new_expense(self.category, items)
            return
        category = choices([(value, value) for value in CATEGORIES], self.category)
        dialog = form_dialog(self, "新建报销项目", [("项目分类", category)])
        if dialog.exec():
            self.start_new_expense(category.currentData(), [])

    def selected_unassigned_materials(self):
        if self.snapshot is None:
            return []
        ids = {item_id for kind, item_id in self.selected_keys() if kind == "attachment"}
        return [item for item in self.snapshot.attachments if item.id in ids and item.expense_id is None]

    def update_expense_actions(self):
        if not hasattr(self, "join_expense_button"):
            return
        self.first_steps.setVisible(
            self.snapshot is not None and not self.snapshot.expenses and self.new_expense_draft is None,
        )
        unassigned = self.selected_unassigned_materials()
        can_join = self.snapshot is not None and self.new_expense_draft is None and any(
            item.category == self.category for item in self.snapshot.expenses
        )
        self.join_expense_button.setEnabled(bool(can_join and unassigned))
        can_create = self.batch_id is not None and self.new_expense_draft is None
        self.new_expense_button.setEnabled(can_create)
        has_unassigned = bool(self.snapshot and self.smart_group_materials(self.snapshot))
        can_group = has_unassigned and can_create and not self.grouping_in_progress
        self.smart_group_overview_button.setEnabled(can_group)
        self.smart_group_button.setEnabled(can_group)
        self.smart_group_button.setVisible(has_unassigned)
        set_style_property(self.new_expense_button, "hasMaterials", can_create and bool(unassigned))
        keys = self.selected_keys()
        selected_projects = {item_id for kind, item_id in keys if kind == "expense"}
        can_batch = can_create and len(selected_projects) > 1 and any(
            item.id in selected_projects and item.status == "pending" for item in self.snapshot.expenses
        )
        self.batch_confirm_button.setVisible(can_batch)
        self.batch_confirm_button.setEnabled(can_batch)
        self.delete_button.setEnabled(bool(keys))
        if self.new_expense_draft is not None:
            hint = "在右侧填写项目，保存后完成新建"
        elif unassigned:
            action = "可新建或加入已有项目" if can_join else "可新建报销项目"
            hint = f"已选 {len(unassigned)} 份附件 · {action}"
        elif keys:
            hint = f"已选 {len(keys)} 项 · 在右侧核对详情"
        else:
            hint = "一笔支出对应一个报销项目 · 按 Ctrl 可多选附件"
        self.selection_hint.setText(hint)

    @staticmethod
    def smart_group_materials(snapshot):
        return [item for item in snapshot.attachments if item.expense_id is None and item.trip_id is None]

    def ask_grouping_ocr(self, count):
        dialog = QMessageBox(QMessageBox.Icon.Information, "附件仍在识别", parent=self)
        dialog.setText(f"当前仍有 {count} 份待整理附件正在识别中。")
        dialog.setInformativeText("等待识别完成后会自动打开归组建议。")
        wait = dialog.addButton("等待识别完成", QMessageBox.ButtonRole.AcceptRole)
        now = dialog.addButton("先按当前结果归组", QMessageBox.ButtonRole.ActionRole)
        cancel = dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(wait)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is wait:
            return "wait"
        if dialog.clickedButton() is now:
            return "now"
        return "cancel"

    def resume_grouping_if_ready(self):
        batch_id = self.grouping_wait_batch
        if batch_id is None or batch_id != self.batch_id:
            return
        if any(item.id in self.ocr_jobs for item in self.smart_group_materials(self.snapshot)):
            return
        self.grouping_wait_batch = None
        if self.new_expense_draft is not None:
            self.notify("识别已完成。保存当前项目后可打开智能归组。")
            return

        self.group_resume_timer.start(0)

    def open_smart_grouping(self):
        if self.stopping or self.grouping_in_progress or self.new_expense_draft is not None or not self.need_batch():
            return
        self.group_resume_timer.stop()
        snapshot = self.store.snapshot(self.batch_id)
        materials = self.smart_group_materials(snapshot)
        if not materials:
            self.notify("本批次没有待整理附件。")
            return
        running = sum(item.id in self.ocr_jobs for item in materials)
        if running:
            decision = self.ask_grouping_ocr(running)
            if decision == "wait":
                self.grouping_wait_batch = snapshot.batch.id
                self.notify("识别完成后将自动打开智能归组建议。")
                self.resume_grouping_if_ready()
                return
            if decision != "now":
                return
            snapshot = self.store.snapshot(self.batch_id)
        self.grouping_wait_batch = None
        self.grouping_in_progress = True
        self.update_expense_actions()
        batch_id = snapshot.batch.id

        def analyze():
            combined_ids = {item.id for item in snapshot.attachments if item.trip_id is None and is_existing_combined_pdf(item)}
            return suggest_groups(snapshot.attachments, combined_pdf_ids=combined_ids)

        def complete(result):
            try:
                if self.batch_id == batch_id and self.new_expense_draft is None:
                    self.show_grouping_result(batch_id, result)
            finally:
                self.grouping_in_progress = False
                self.update_expense_actions()

        def failed(message):
            self.grouping_in_progress = False
            self.update_expense_actions()
            if self.batch_id == batch_id:
                self.warn(f"无法生成智能归组建议。\n{message}")

        if running:
            try:
                result = suggest_groups(snapshot.attachments)
            except (TypeError, ValueError) as error:
                failed(str(error))
            else:
                complete(result)
        else:
            self.notify(f"正在检查 {len(materials)} 份待整理附件。")
            self.run_job(analyze, complete, failed, priority=1)

    def show_grouping_result(self, batch_id, result):
        dialog = GroupingDialog(result, self.store.snapshot(batch_id).trips, self)
        try:
            if not dialog.exec():
                return
            trip_id = dialog.selected_trip_id()
            suggestions = dialog.selected_suggestions()
            discard_ids = dialog.duplicate_attachment_ids_to_remove() & result.duplicate_attachment_ids
        finally:
            dialog.deleteLater()
        drafts = [PendingExpenseDraft(
            category=suggestion.category, title=suggestion.title, date=suggestion.date, kind=suggestion.kind,
            trip_id=trip_id if suggestion.category == "差旅" else None, notes="\n".join(suggestion.warnings),
            attachments=suggestion.attachments,
        ) for suggestion in suggestions]
        selected_ids = {item.id for draft in drafts for item in draft.attachments}
        candidates = {item.id: item for item in result.ungrouped}
        candidates.update((item.id, item) for suggestion in result.suggestions for item in suggestion.attachments)
        discarded = [candidates[item_id] for item_id in sorted((discard_ids - selected_ids) & candidates.keys())]
        try:
            created = self.store.create_pending_expenses(batch_id, drafts, discard_duplicates=discarded)
        except (ValueError, OSError, DatabaseError) as error:
            self.refresh()
            self.warn(f"未应用归组和清理，请重新查看智能归组建议。\n{error}")
            return
        for item in discarded:
            self.ocr_jobs.pop(item.id, None)
        if created:
            self.clear_filters()
            self.refresh(("expense", created[0].id))
            lane = self.lanes[created[0].category]
            lane.scrollToItem(lane.currentItem())
            lane.setFocus()
            summary = f"已生成 {len(created)} 笔待核对项目，确认后计入报销。"
        else:
            summary = ""
            if discarded:
                self.refresh()
        if discarded:
            summary += f"已从本批次移除 {len(discarded)} 份疑似重复散页，原始文件已保留。"
        if summary:
            self.notify(summary)

    def start_new_expense(self, category, items):
        trips = {item.trip_id for item in items if item.trip_id is not None}
        trip_id = next(iter(trips)) if len(trips) == 1 else None
        if category == "差旅" and not trips and len(self.snapshot.trips) == 1:
            trip_id = self.snapshot.trips[0].id
        self.new_expense_draft = Expense(
            id=0, batch_id=self.batch_id, category=category, title="", date="", amount_cents=None,
            status="pending", trip_id=trip_id, kind="", notes="", amount_mode="vouchers",
        )
        self.new_expense_items = tuple(item.id for item in items)
        self.refresh_details(items[0].id if items else None)
        self.update_expense_actions()
        self.expense_inputs[0].setFocus(Qt.FocusReason.OtherFocusReason)
        self.expense_inputs[0].selectAll()

    def clear_new_expense(self):
        self.new_expense_draft = None
        self.new_expense_items = ()

    def cancel_new_expense(self):
        self.clear_new_expense()
        self.refresh_details()
        self.update_expense_actions()
        self.notify("已取消新建报销项目。")

    def group_selected(self, *, existing=False):
        if not self.need_batch():
            return
        items = self.selected_unassigned_materials()
        if not items:
            self.notify("请选中尚未归入项目的附件。")
            return
        if not existing:
            self.start_new_expense(self.category, items)
            return
        cards = [
            (f"{e.title or '未命名项目'} · ¥{money(e.amount_cents) or '待填'} · {PROJECT_STATUS_LABELS[e.status]}", e.id)
            for e in self.snapshot.expenses if e.category == self.category
        ]
        if not cards:
            self.notify("这一栏暂无报销项目，可用所选附件新建。")
            return
        target = choices(cards)
        dialog = form_dialog(self, "加入已有项目", [
            ("选择项目", target),
            ("", label(f"将加入 {len(items)} 份附件。加入后请核对申报金额并重新确认。", "muted")),
        ])
        if not dialog.exec():
            return
        try:
            expense = self.store.group_attachments(self.batch_id, self.category, [item.id for item in items], target.currentData())
        except (ValueError, OSError) as error:
            self.warn(error)
            return
        self.refresh(("expense", expense.id), attachment_id=items[0].id)
        self.notify("附件已加入，请核对申报金额并重新确认。")

    def move_items(self, category, keys, target):
        if not keys or self.snapshot is None:
            return
        expense_id = self.target_expense_id(target)
        if expense_id is not None and any(kind == "expense" for kind, _ in keys):
            self.notify("将附件拖到项目上可归入。移动项目请拖到分类空白处。")
            return
        attachments = {item.id: item for item in self.snapshot.attachments}
        moving_expenses = {item_id for kind, item_id in keys if kind == "expense"}
        moved = 0
        detached = 0
        try:
            for kind, item_id in keys:
                if kind == "expense":
                    item = self.expense(item_id)
                    if item and item.category != category:
                        self.store.update_expense(item_id, category=category, trip_id=None)
                        moved += 1
                else:
                    item = attachments[item_id]
                    if item.expense_id in moving_expenses:
                        continue
                    if item.expense_id == expense_id and item.category == category:
                        continue
                    self.store.update_attachment(item_id, category=category, expense_id=expense_id, trip_id=None)
                    moved += 1
                    if expense_id is None and item.expense_id is not None:
                        detached += 1
            if moved:
                self.clear_new_expense()
                select = ("expense", expense_id) if expense_id is not None else tuple(keys[0])
                self.refresh(select, attachment_id=keys[0][1] if expense_id is not None else None)
                if expense_id is not None:
                    message = f"已向项目添加 {moved} 份附件。"
                elif detached == moved:
                    message = f"已移出 {detached} 份附件，请重新核对原项目。"
                else:
                    message = f"已移动 {moved} 项到「{category}」。"
                self.notify(message)
        except (ValueError, OSError, KeyError) as error:
            self.warn(error)
            self.refresh()

    def remove_selected(self):
        self.remove_records(self.selected_keys())

    def remove_records(self, keys):
        if not keys or self.snapshot is None:
            return
        ids = set(keys)
        expenses = [item for item in self.snapshot.expenses if ("expense", item.id) in ids]
        materials = [item for item in self.snapshot.attachments if ("attachment", item.id) in ids]
        if expenses and materials:
            self.notify("请分别选择项目或附件再删除。")
            return
        if expenses:
            title = "删除项目"
            names = [item.title or "未命名项目" for item in expenses]
            expense_ids = {item.id for item in expenses}
            attached = sum(item.expense_id in expense_ids for item in self.snapshot.attachments)
            consequence = f"保留 {attached} 份附件，可重新归入其他项目。"
            if any(item.status == "included" for item in expenses):
                consequence = "已计入的项目金额将从合计中移除。\n" + consequence
        elif materials:
            title = "删除附件"
            names = [item.original_name for item in materials]
            consequence = ""
            included = {item.id for item in self.snapshot.expenses if item.status == "included"}
            if any(item.expense_id in included for item in materials):
                consequence = "受影响的项目需要重新确认。"
        else:
            return
        listed = "\n".join(f"· {name}" for name in names[:6])
        if len(names) > 6:
            listed += f"\n…共 {len(names)} 项"
        message = f"确认{title}？\n{listed}"
        if consequence:
            message += f"\n\n{consequence}"
        dialog = QMessageBox(QMessageBox.Icon.Question, title, message, parent=self)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        confirm = dialog.addButton(title, QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(confirm)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is not confirm:
            return
        try:
            for expense in expenses:
                self.store.delete_expense(expense.id)
            for material in materials:
                self.store.remove_attachment(material.id)
                self.ocr_jobs.pop(material.id, None)
        except (ValueError, OSError, KeyError) as error:
            self.warn(error)
        else:
            self.notify(f"已删除 {len(expenses)} 个项目。" if expenses else f"已删除 {len(materials)} 份附件。")
        self.clear_new_expense()
        removed = next((item for item in materials if self.selected == ("attachment", item.id)), None)
        self.refresh(("expense", removed.expense_id) if removed and removed.expense_id is not None else None)

    def recognize_batch(self):
        if self.snapshot:
            for item in self.snapshot.attachments:
                self.queue_ocr(item)

    def queue_ocr(self, item):
        if item.id in self.ocr_jobs:
            return
        token = object()
        self.ocr_jobs[item.id] = token
        self.notify(f"识别队列中有 {len(self.ocr_jobs)} 份附件。")

        def complete(result):
            # Deletion can allow SQLite to reuse an ID while an old job finishes.
            if self.ocr_jobs.get(item.id) is not token:
                return
            self.ocr_jobs.pop(item.id)
            try:
                self.store.update_attachment(item.id, recognition=result)
            except (ValueError, KeyError):
                return
            self.notify(f"识别结果已保存，剩余 {len(self.ocr_jobs)} 份。")
            if self.batch_id == item.batch_id:
                self.snapshot = self.store.snapshot(self.batch_id)
            if self.current_attachment is not None and self.current_attachment.id == item.id:
                self.update_candidates(result)
                if self.prefill_voucher:
                    self.prefill_voucher()
            if self.batch_id == item.batch_id:
                if self.update_expense_suggestions:
                    self.update_expense_suggestions(item.id)
                if self.update_amount_preview:
                    self.update_amount_preview()
                self.resume_grouping_if_ready()

        self.run_job(
            lambda: recognize(item.path, self.model_dir, is_cancelled=lambda: self.stopping),
            complete,
            lambda message: complete({"warnings": [f"无法识别，可手动填写。{message}"]}),
        )

    def pick_details(self):
        kind, id = self.selected
        project_id = id if kind == "expense" else self.target_expense_id(self.selected)
        if project_id is None or project_id != self.inspected_project_id:
            self.refresh_details()
            return
        if kind == "expense":
            self.detail_tabs.setCurrentWidget(self.project_scroll)
            return
        if self.attachment_picker is not None:
            self.attachment_picker.setCurrentIndex(self.attachment_picker.findData(id))
        self.detail_tabs.setCurrentWidget(self.attachment_scroll)

    def show_detail_status(self, text, state=""):
        self.detail_status.setText(text)
        set_style_property(self.detail_status, "state", state)
        self.detail_status.setVisible(bool(text))

    def show_project_file_preview(self):
        if self.project_file_preview is not None:
            self.detail_tabs.setCurrentWidget(self.project_scroll)
            self.project_scroll.ensureWidgetVisible(self.project_file_preview, 0, 4)

    def refresh_details(self, attachment_id=None):
        self.trip_field_refresh = None
        self.action_panel.hide()
        for layout in (self.project_form, self.attachment_layout, self.detail_actions):
            clear_widgets(layout)
        for scroll in (self.project_scroll, self.attachment_scroll):
            scroll.verticalScrollBar().setValue(0)
        self.inspected_project_id = None
        self.attachment_picker = None
        self.current_attachment = None
        self.capture_voucher = None
        self.capture_expense_fields = None
        self.prefill_voucher = None
        self.voucher_drafts = {}
        self.expense_inputs = None
        self.update_amount_preview = None
        self.update_expense_suggestions = None
        self.update_export_preview = None
        self.project_file_preview = None
        self.project_file_jump.hide()
        self.add_current_project_attachment.hide()
        self.preview_key = None
        self.preview.message("选中附件后，在这里查看原件")
        self.set_page_controls(0)
        self.detail_title.setText("报销详情")
        self.show_detail_status("")
        draft = self.new_expense_draft
        set_style_property(self.form_panel, "creating", draft is not None)
        self.entry_hint.setVisible(draft is not None)
        if self.snapshot is None or (self.selected is None and draft is None):
            self.preview_panel.setVisible(False)
            self.detail_tabs.setTabVisible(0, True)
            self.detail_tabs.setTabVisible(1, False)
            self.detail_tabs.setTabText(0, "开始使用")
            if self.snapshot is None:
                return
            if self.snapshot.expenses or self.snapshot.attachments:
                self.detail_title.setText("选择要核对的项目或附件")
                self.detail_tabs.setTabText(0, "操作提示")
                self.project_form.addWidget(label("点项目，核对这笔支出", "sectionTitle"))
                self.project_form.addWidget(label("检查发生日期和申报金额，确认后才计入批次合计。", "muted"))
                self.project_form.addSpacing(8)
                self.project_form.addWidget(label("点附件，查看原件", "sectionTitle"))
                self.project_form.addWidget(label("可核对识别结果、调整附件用途。", "muted"))
            else:
                self.detail_title.setText("一个报销项目包含什么？")
                self.project_form.addWidget(label("例如：打车去会场", "sectionTitle"))
                self.project_form.addWidget(label("把这趟打车的发票和行程单放进同一个项目。核对这一趟实际申报的金额后，再确认计入。", "muted"))
            self.project_form.addStretch()
            return
        self.detail_tabs.setTabText(0, "项目信息")
        kind, item_id = self.selected or (None, None)
        item = next((a for a in self.snapshot.attachments if a.id == item_id), None) if kind == "attachment" else None
        expense_id = item_id if kind == "expense" else None
        if item is not None:
            expense_id = item.expense_id
        expense = draft or self.expense(expense_id)
        if draft:
            items = [a for a in self.snapshot.attachments if a.id in self.new_expense_items]
        elif expense:
            items = [a for a in self.snapshot.attachments if a.expense_id == expense.id]
        else:
            items = [item] if item else []
        self.preview_panel.setVisible(bool(items) and self.preview_dialog is None)
        self.detail_tabs.setTabVisible(0, bool(expense))
        self.detail_tabs.setTabVisible(1, bool(items))
        self.detail_tabs.setTabText(1, f"附件 · {len(items)}" if items else "附件")
        if expense:
            self.action_panel.show()
            self.inspected_project_id = expense.id or None
            name = expense.title or "未命名项目"
            self.detail_title.setText(f"新建项目 · {expense.category}" if draft else name)
            if not draft:
                self.add_current_project_attachment.show()
                self.show_detail_status(PROJECT_STATUS_LABELS[expense.status], expense.status)
            self.expense_form(expense, items)
        else:
            self.detail_title.setText("附件")
            if item and item.trip_id is not None:
                self.show_detail_status("随行程导出", "archived")
            else:
                self.show_detail_status("待整理", "unassigned")
        if items:
            active_id = attachment_id or (item.id if item else None)
            if len(items) > 1:
                self.attachment_picker = choices([(a.original_name, a.id) for a in items], active_id)
                self.attachment_picker.setAccessibleName("选择项目附件")
                self.attachment_layout.addWidget(self.attachment_picker)
            else:
                self.attachment_layout.addWidget(label(items[0].original_name, "sectionTitle"))
            holder = QWidget()
            self.attachment_layout.addWidget(holder)

            def choose_attachment():
                if self.current_attachment and self.capture_voucher:
                    self.voucher_drafts[self.current_attachment.id] = self.capture_voucher()
                chosen_id = self.attachment_picker.currentData() if self.attachment_picker else items[0].id
                chosen = next(a for a in self.snapshot.attachments if a.id == chosen_id)
                self.attachment_form(chosen, holder)
                if self.update_amount_preview:
                    self.update_amount_preview()

            if self.attachment_picker is not None:
                self.attachment_picker.currentIndexChanged.connect(choose_attachment)
            choose_attachment()
        self.project_form.addStretch()
        self.attachment_layout.addStretch()
        show_attachment = bool(items) and kind == "attachment" and not draft
        self.detail_tabs.setCurrentWidget(self.attachment_scroll if show_attachment else self.project_scroll)

    @staticmethod
    def recognized_cents(result):
        total = result.get("total_cents")
        return total if total is not None else result.get("paid_cents")

    def voucher_draft(self, item, cached=None):
        result = item.recognition or {}
        draft = dict(cached) if cached is not None else {
            "kind": item.kind,
            "amount": money(item.amount_cents),
            "invoice_number": item.invoice_number,
            "trip_id": item.trip_id,
            "amount_role": item.amount_role,
        }
        edited = set(draft.get("edited_fields", ()))
        suggestions = {"kind": result.get("kind") or "", "amount": money(self.recognized_cents(result)),
                       "invoice_number": result.get("invoice_number") or ""}
        for field, value in suggestions.items():
            if not draft[field] and field not in edited:
                draft[field] = value
        return draft

    @staticmethod
    def voucher_fields(draft):
        return dict(kind=draft["kind"], amount_cents=parse_cents(draft["amount"]),
                    invoice_number=draft["invoice_number"], trip_id=draft["trip_id"],
                    amount_role=draft.get("amount_role", "auto"))

    def expense_voucher_drafts(self, item_ids):
        for item in self.snapshot.attachments:
            if item.id not in item_ids:
                continue
            if self.current_attachment is not None and self.current_attachment.id == item.id and self.capture_voucher:
                draft = self.capture_voucher()
            else:
                draft = self.voucher_draft(item, self.voucher_drafts.get(item.id))
            yield item, draft

    def expense_vouchers(self, item_ids):
        return {item.id: {**self.voucher_fields(draft), "trip_id": None}
                for item, draft in self.expense_voucher_drafts(item_ids)}

    @staticmethod
    def preview_cents(text):
        try:
            return parse_cents(text)
        except ValueError:
            return None

    def draft_export_preview(self, expense, item_ids):
        if expense.id == 0:
            # An unsaved project will follow the saved projects when assigning names.
            expense = replace(expense, id=max((item.id for item in self.snapshot.expenses), default=0) + 1)
        expenses = tuple(item for item in self.snapshot.expenses if item.id != expense.id) + (expense,)
        drafts = {
            item.id: replace(item, expense_id=expense.id, trip_id=None, kind=draft["kind"],
                             amount_cents=self.preview_cents(draft["amount"]), amount_role=draft["amount_role"],
                             invoice_number=draft["invoice_number"].strip())
            for item, draft in self.expense_voucher_drafts(item_ids)
        }
        snapshot = replace(self.snapshot, expenses=expenses,
                           attachments=tuple(drafts.get(item.id, item) for item in self.snapshot.attachments))
        return preview_expense_files(snapshot, expense.id)

    def expense_form(self, expense, items):
        item_ids = {item.id for item in items}
        box = QWidget()
        fields = QFormLayout(box)
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        hint_title = suggest_expense_title(items) if expense.status == "pending" and not expense.title else ""
        mode = expense.amount_mode
        if mode == "legacy" and expense.amount_cents is None:
            mode = "vouchers"
        new = expense.id == 0
        self.expense_inputs = (
            edit(expense.title or hint_title, "例：购物、住宿 2 晚"),
            DateField(expense.date),
            edit(money(expense.amount_cents), "本笔实际申报金额"),
        )
        title, day, amount = self.expense_inputs
        kind = choices([("请选择", "")] + [(value, value) for value in EXPENSE_KINDS], expense.kind)
        kind.setAccessibleName("支出类型")
        trip = None
        notes = edit(expense.notes, "日期来源、申报差异或分摊说明")
        fields.addRow("项目名称", title)
        date_row = QWidget()
        date_layout = QVBoxLayout(date_row)
        date_layout.setContentsMargins(0, 0, 0, 0)
        date_layout.setSpacing(2)
        date_layout.addWidget(day)
        date_note = label("", "muted")
        date_note.setAccessibleName("发生日期来源")
        date_layout.addWidget(date_note)
        fields.addRow("发生日期", date_row)
        manually_edited = set()
        suggestion = None

        def update_date_note():
            if suggestion is None:
                return
            text = suggestion.date_source
            if suggestion.date and day.text() != suggestion.date:
                text = f"附件建议 {suggestion.date} · {text}"
            if suggestion.conflicting_dates:
                conflict = f"有 {len(suggestion.conflicting_dates)} 个候选日期，请核对"
                text = f"{text} · {conflict}" if text else conflict
            date_note.setText(text)
            date_note.setToolTip("候选日期 " + "、".join(suggestion.conflicting_dates) if suggestion.conflicting_dates else "")
            date_note.setVisible(bool(text))

        def update_suggestions(changed_item_id=None):
            nonlocal suggestion
            if changed_item_id is not None and changed_item_id not in item_ids:
                return
            materials = (item for item in self.snapshot.attachments if item.id in item_ids)
            suggestion = suggest_expense_fields(materials, title=title.text())
            if not day.text() and "date" not in manually_edited and suggestion.date:
                day.setText(suggestion.date)
            if not kind.currentData() and "kind" not in manually_edited and suggestion.kind:
                kind.setCurrentIndex(kind.findData(suggestion.kind))
            update_date_note()

        day.edited.connect(lambda: manually_edited.add("date"))
        day.entry.textChanged.connect(update_date_note)
        kind.activated.connect(lambda _: manually_edited.add("kind"))
        title.textChanged.connect(lambda _: update_suggestions())
        self.update_expense_suggestions = update_suggestions
        update_suggestions()
        amount_row = QWidget()
        amount_layout = QHBoxLayout(amount_row)
        amount_layout.setContentsMargins(0, 0, 0, 0)
        amount_layout.addWidget(amount, 1)
        note_row = QWidget()
        note_layout = QHBoxLayout(note_row)
        note_layout.setContentsMargins(0, 0, 0, 0)
        amount_note = label("", "muted")
        note_layout.addWidget(amount_note, 1)

        def update_amount():
            try:
                total = voucher_total_cents(self.expense_vouchers(item_ids).values())
            except ValueError:
                total = None
            if mode == "vouchers":
                amount.setText(money(total))
            if self.update_export_preview:
                self.update_export_preview()
            use_total.setEnabled(total is not None)
            keep_amount.hide()
            if total is None:
                amount_note.setText("附件金额待核，可手动填写申报金额。" if items else "可手动填写申报金额。")
                return
            claim = self.preview_cents(amount.text())
            text = f"附件合计 ¥{money(total)}"
            if mode == "vouchers":
                text += " · 随附件更新"
            else:
                if claim is not None and claim != total:
                    text += f" · 与申报相差 ¥{money(abs(total - claim))}"
                    keep_amount.setVisible(mode == "legacy")
                if mode == "manual":
                    text += " · 手动申报"
            amount_note.setText(text)

        def use_voucher_total():
            nonlocal mode
            mode = "vouchers"
            update_amount()

        def use_manual_amount():
            nonlocal mode
            mode = "manual"
            update_amount()

        use_total = button("按附件合计", use_voucher_total)
        use_total.setToolTip("优先累计独立发票或车票，没有时使用订单；明确标记的补充材料始终不计金额。")
        keep_amount = button("保留申报金额", use_manual_amount)
        amount_layout.addWidget(use_total)
        note_layout.addWidget(keep_amount)
        amount.textEdited.connect(use_manual_amount)
        fields.addRow("申报金额（元）", amount_row)
        fields.addRow(note_row)
        self.update_amount_preview = update_amount
        update_amount()
        if expense.category == "差旅":
            trip_card, trip = self.trip_field(expense.trip_id, day)
            self.project_form.addWidget(trip_card)
        self.project_form.addWidget(box)
        if items:
            file_preview = ProjectExportPreview()
            self.project_file_preview = file_preview
            self.project_form.addWidget(file_preview)
            self.project_file_jump.show()

            def update_export():
                day_text = day.text().strip()
                try:
                    normalized_day = date.fromisoformat(day_text).isoformat()
                except ValueError:
                    normalized_day = ""
                if day_text not in (normalized_day, normalized_day.replace("-", "")):
                    normalized_day = ""
                draft = replace(expense, title=title.text().strip(), date=normalized_day,
                                amount_cents=self.preview_cents(amount.text()), kind=kind.currentData(),
                                trip_id=trip.currentData() if trip is not None else None)
                file_preview.show_files(self.draft_export_preview(draft, item_ids))
                self.project_file_jump.setToolTip(file_preview.summary.text())

            self.update_export_preview = update_export
            title.textChanged.connect(update_export)
            day.entry.textChanged.connect(update_export)
            kind.currentIndexChanged.connect(update_export)
            if trip is not None:
                trip.currentIndexChanged.connect(update_export)
            update_export()

        optional = QWidget()
        optional_fields = QFormLayout(optional)
        optional_fields.setContentsMargins(0, 0, 0, 0)
        optional_fields.addRow("支出类型", kind)
        optional_fields.addRow("备注说明", notes)
        extra = QPushButton("更多信息（选填）")
        extra.setCheckable(True)
        extra.setChecked(bool(expense.kind or expense.notes))
        optional.setVisible(extra.isChecked())

        def update_extra_label():
            value = kind.currentData()
            extra.setText(f"更多信息（选填） · {value}" if value else "更多信息（选填）")

        kind.currentIndexChanged.connect(update_extra_label)
        update_extra_label()
        extra.toggled.connect(optional.setVisible)
        self.project_form.addWidget(extra, alignment=Qt.AlignmentFlag.AlignLeft)
        self.project_form.addWidget(optional)

        def capture_fields(status):
            vouchers = self.expense_vouchers(item_ids)
            return vouchers, dict(
                title=title.text(), date=day.text(), amount_cents=None if mode == "vouchers" else parse_cents(amount.text()),
                amount_mode=mode, kind=kind.currentData(), trip_id=trip.currentData() if trip is not None else None,
                notes=notes.text(), status=status,
            )

        self.capture_expense_fields = capture_fields

        def save(status):
            try:
                active_id = self.current_attachment.id if self.current_attachment else None
                vouchers, fields_to_save = capture_fields(status)
                fields_to_save["pending_ocr_ids"] = self.ocr_jobs.keys()
                if new:
                    saved = self.store.create_expense_with_vouchers(
                        self.batch_id, expense.category, vouchers, **fields_to_save,
                    )
                else:
                    saved = self.store.save_expense_with_vouchers(expense.id, vouchers, **fields_to_save)
            except (ValueError, OSError, DatabaseError) as error:
                self.warn(error)
                return
            self.clear_new_expense()
            if not new and expense.status == "pending" and status == "included":
                self.select_after_confirmation(saved, active_id)
            else:
                self.refresh(("expense", saved.id), attachment_id=active_id)
                self.notify(f"已保存 · {PROJECT_STATUS_LABELS[status]}")

        if expense.status == "archived":
            self.project_form.addWidget(label("这是旧版的材料项目，不计金额。可继续保存，也可核对后计入报销。", "muted"))
            self.project_form.addWidget(button("保存材料项目", lambda: save("archived")), alignment=Qt.AlignmentFlag.AlignLeft)

        if new:
            self.detail_actions.addWidget(button("取消新建", self.cancel_new_expense))
        self.detail_actions.addStretch(1)
        save_pending = button("保存待核对", lambda: save("pending"), large=True)
        save_pending.setToolTip("保存项目和附件的修改，待确认后再计入金额。")
        self.detail_actions.addWidget(save_pending)
        include = button("确认并计入", lambda: save("included"), True)
        include.setToolTip("保存项目和附件的修改，将申报金额计入合计。")
        self.detail_actions.addWidget(include)

    def attachment_form(self, item, holder):
        previous = holder.layout()
        if previous:
            clear_widgets(previous)
            fields = previous
        else:
            fields = QFormLayout(holder)
            fields.setContentsMargins(0, 0, 0, 0)
            fields.setVerticalSpacing(8)
        self.current_attachment = item
        self.page = 0
        in_expense = self.expense_inputs is not None
        draft = self.voucher_draft(item, self.voucher_drafts.get(item.id))
        edited_fields = set(draft.get("edited_fields", ()))
        kind = choices([("请选择", "")] + [(value, value) for value in KINDS], draft["kind"])
        kind.setAccessibleName("附件类型")
        amount = edit(draft["amount"], "附件金额，可空")
        amount.setAccessibleName("附件金额")
        number = edit(draft["invoice_number"], "用于本地查重，可空")
        role = choices([("自动判断", "auto"), ("补充材料（不计金额）", "supporting")], draft.get("amount_role", "auto"))
        role.setAccessibleName("附件用途")
        trip = choices([("暂不关联", None)] + [(t.name, t.id) for t in self.snapshot.trips], draft["trip_id"])
        fields.addRow("附件类型", kind)
        fields.addRow("附件用途", role)
        role_note = label("", "muted")
        fields.addRow(role_note)

        def explain_role():
            if role.currentData() == "supporting":
                text = "随项目导出，附件金额不参与合计。"
            elif kind.currentData() in ("发票", "车票"):
                text = "金额凭证：参与合计，同号发票只计一次。"
            elif kind.currentData() == "订单":
                text = "没有发票或车票时，使用订单金额。"
            else:
                text = "有发票或订单时，支付记录等不重复累加。"
            role_note.setText(text)

        role.currentIndexChanged.connect(explain_role)
        kind.currentIndexChanged.connect(explain_role)
        explain_role()
        fields.addRow("附件金额（元）", amount)
        fields.addRow("发票号码", number)
        if not in_expense and item.category == "差旅":
            trip_card, trip = self.trip_field(draft["trip_id"])
            fields.addRow(label("行程补充材料可直接选择行程；需要报销的支出请新建项目。", "muted"))
            fields.addRow(trip_card)
        self.current_recognition = item.recognition or {}

        def fill_missing(*, automatic=False):
            result = self.current_recognition
            if not kind.currentData() and not (automatic and "kind" in edited_fields):
                type_index = kind.findData(result.get("kind"))
                if type_index >= 0:
                    kind.setCurrentIndex(type_index)
            cents = self.recognized_cents(result)
            if not amount.text() and cents is not None and not (automatic and "amount" in edited_fields):
                amount.setText(money(cents))
            if not number.text() and result.get("invoice_number") and not (automatic and "invoice_number" in edited_fields):
                number.setText(result["invoice_number"])

        def adopt():
            fill_missing()
            result = self.current_recognition
            if self.expense_inputs:
                title, _, _ = self.expense_inputs
                if not title.text() and result.get("title"):
                    title.setText(result["title"])
                self.update_expense_suggestions()
            self.notify("已将可用候选填入空白字段，请对照原件核对。")

        def capture():
            return dict(kind=kind.currentData(), amount=amount.text(), invoice_number=number.text(),
                        trip_id=trip.currentData() if not in_expense else None, amount_role=role.currentData(),
                        edited_fields=sorted(edited_fields))

        self.capture_voucher = capture
        self.prefill_voucher = partial(fill_missing, automatic=True)
        kind.activated.connect(lambda _: edited_fields.add("kind"))
        amount.textEdited.connect(lambda _: edited_fields.add("amount"))
        number.textEdited.connect(lambda _: edited_fields.add("invoice_number"))
        if self.update_amount_preview:
            kind.currentIndexChanged.connect(self.update_amount_preview)
            amount.textChanged.connect(self.update_amount_preview)
            number.textChanged.connect(self.update_amount_preview)
            role.currentIndexChanged.connect(self.update_amount_preview)

        def save():
            try:
                draft = capture()
                self.current_attachment = self.store.update_attachment(item.id, **self.voucher_fields(draft))
            except (ValueError, OSError) as error:
                self.warn(error)
                return
            self.voucher_drafts[item.id] = draft
            self.refresh(update_details=False)
            if draft["trip_id"] is not None:
                self.notify("已关联到行程，作为行程附件导出。")
            else:
                self.notify("附件已保存。可用看板下方的按钮将附件归入报销项目。")

        recognition_header = QWidget()
        header = QHBoxLayout(recognition_header)
        header.setContentsMargins(0, 0, 0, 0)
        self.recognition_summary = label("", "muted")
        header.addWidget(self.recognition_summary, 1)
        toggle = QPushButton("展开识别明细")
        toggle.setCheckable(True)
        header.addWidget(toggle)
        fields.addRow(recognition_header)

        detail = QWidget(objectName="recognitionDetail")
        detail.setVisible(False)
        content = QVBoxLayout(detail)
        content.setContentsMargins(8, 8, 8, 8)
        self.candidate_label = label("", "muted")
        self.candidate_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        content.addWidget(self.candidate_label)
        row = QHBoxLayout()
        row.addWidget(button("重新识别", lambda: self.queue_ocr(item)))
        row.addWidget(button("补全空白字段", adopt))
        row.addStretch(1)
        content.addLayout(row)
        fields.addRow(detail)

        def show_recognition(opened):
            detail.setVisible(opened)
            toggle.setText("收起识别明细" if opened else "展开识别明细")

        toggle.toggled.connect(show_recognition)
        self.update_candidates(self.current_recognition)
        if not in_expense:
            fields.addRow(button("保存附件", save))
        self.load_preview()

    def update_candidates(self, result):
        self.current_recognition = result
        parts = [result.get("kind") or "待核对"]
        cents = self.recognized_cents(result)
        if cents is not None:
            parts.append(f"¥{money(cents)}")
        self.recognition_summary.setText("识别结果 · " + " · ".join(parts))
        evidence = result.get("evidence") or {}
        labels = {
            "invoice_number": "发票号码", "invoice_date": "开票日期", "expense_date": "发生日期", "subtotal_cents": "未税",
            "tax_cents": "税额", "total_cents": "价税或合计", "paid_cents": "实付（扣除已识别退款）" if result.get("refund_cents") is not None else "实付",
            "charged_cents": "原支付", "refund_cents": "已退款",
        }
        lines = [f"识别候选 · {result.get('kind') or '类型待核'}"] if result else ["识别候选将在此处显示。"]
        for key, name in labels.items():
            value = result.get(key)
            if value is not None and value != "":
                source = evidence.get(key) or {}
                location = [source.get("source"), f"第 {source['page']} 页" if source.get("page") else None]
                details = " · ".join(part for part in location if part)
                suffix = f"（{details}）" if details else ""
                lines.append(f"{name}  {money(value) if key.endswith('_cents') else value}{suffix}")
        related = self.matching_expenses(result)
        if related:
            lines.append("号码相同，可核对是否归入已有项目：" + "、".join(related))
        lines.extend(result.get("warnings") or [])
        self.candidate_label.setText("\n".join(lines))

    def matching_expenses(self, result):
        if not self.snapshot or self.current_attachment.expense_id is not None:
            return []
        matches = set()
        for item in self.snapshot.attachments:
            if item.expense_id is None:
                continue
            candidate = item.recognition or {}
            for key in ("invoice_number", "order_number"):
                value = result.get(key)
                if value and (candidate.get(key) == value or (key == "invoice_number" and item.invoice_number == value)):
                    matches.add(item.expense_id)
        return [item.title or "未命名项目" for item in self.snapshot.expenses if item.id in matches]

    def change_page(self, delta):
        if 0 <= self.page + delta < self.page_count:
            self.page += delta
            self.load_preview()

    def update_zoom_controls(self):
        ratio = self.preview.zoom_ratio()
        self.zoom_label.setText(f"{ratio:.0%}" if ratio else "")
        self.zoom_out.setEnabled(ratio > self.preview.MIN_ZOOM)
        self.zoom_in.setEnabled(0 < ratio < self.preview.MAX_ZOOM)
        for control in (self.zoom_fit, self.zoom_actual):
            control.setEnabled(bool(ratio))
        self.preview_expand.setEnabled(bool(ratio) or self.preview_dialog is not None)
        self.preview_text_toggle.setEnabled(bool(ratio))
        if not ratio:
            self.preview_text_status.clear()
            self.preview_text_status.setToolTip("")
        self.update_preview_ocr_control()

    def set_preview_text_mode(self, enabled):
        self.preview.set_text_mode(enabled)
        self.update_preview_tooltip()
        self.preview_text_status.clear()
        self.preview_text_status.setToolTip("")
        self.update_preview_ocr_control()
        if enabled:
            self.preview.image.setFocus()
            self.load_preview_text()

    def update_preview_tooltip(self):
        if self.preview.text_mode:
            hint = "拖动选中文字，按 Ctrl+C 复制"
        elif self.preview_dialog is not None:
            hint = "双击预览或按 Esc 返回工作台"
        else:
            hint = "双击预览放大查看"
        self.preview.setToolTip(hint)

    def copy_preview_text(self):
        text = self.preview.selected_text()
        if text:
            QApplication.clipboard().setText(text)
            self.preview_text_status.setText("已复制所选文字")

    def active_preview_text_key(self):
        if self.preview_key and self.preview.text_mode and self.preview.base_width:
            page_key = self.preview_key[:2]
            return (*page_key, page_key in self.preview_forced_ocr)
        return None

    def update_preview_ocr_control(self):
        key = self.active_preview_text_key()
        forced = bool(key and key[2])
        current = self.preview.page_text
        native = bool(key and current and current.source == "pdf")
        self.preview_ocr.setVisible(forced or native)
        self.preview_ocr.setText("使用 PDF 原文" if forced else "OCR 识别本页")
        self.preview_ocr.setToolTip(
            "切换到 PDF 自带的文字层" if forced else "识别本页图像，可读取 PDF 文字层未覆盖的区域"
        )

    def switch_preview_text_source(self):
        key = self.active_preview_text_key()
        if key is None:
            return
        page_key = key[:2]
        if key[2]:
            self.preview_forced_ocr.discard(page_key)
        else:
            self.preview_forced_ocr.add(page_key)
        self.preview.set_page_text(None)
        self.preview.image.setFocus()
        self.load_preview_text()

    def load_preview_text(self):
        key = self.active_preview_text_key()
        if key is None:
            return

        def show(result):
            self.preview.set_page_text(result)
            if not result.glyphs:
                hint = "本页没有可选文字"
            elif result.source == "ocr":
                hint = "OCR 文字"
            else:
                hint = "拖动选中"
            self.preview_text_status.setText(hint)
            self.preview_text_status.setToolTip(hint)
            self.update_preview_ocr_control()

        if key in self.preview_text_cache:
            self.preview_text_cache.move_to_end(key)
            show(self.preview_text_cache[key])
            return
        self.preview_text_status.setText("正在读取本页文字…")
        self.preview_text_status.setToolTip("")
        self.update_preview_ocr_control()
        if key in self.pending_preview_text:
            return
        self.pending_preview_text.add(key)

        def complete(result):
            self.pending_preview_text.discard(key)
            self.preview_text_cache[key] = result
            if len(self.preview_text_cache) > 8:
                self.preview_text_cache.popitem(last=False)
            if self.active_preview_text_key() == key:
                show(result)

        def failed(message):
            self.pending_preview_text.discard(key)
            active = self.active_preview_text_key() == key
            if key[2]:
                self.preview_forced_ocr.discard(key[:2])
            if active:
                if key[2]:
                    self.load_preview_text()
                self.preview_text_status.setText("本页 OCR 失败" if key[2] else "无法读取本页文字")
                self.preview_text_status.setToolTip(message)

        path, page, force_ocr = key
        self.run_job(
            lambda: extract_preview_text(path, page, self.model_dir, force_ocr=force_ocr), complete, failed, priority=1,
        )

    def toggle_preview(self):
        if self.preview_dialog is not None:
            self.preview_dialog.accept()
            return
        if self.current_attachment is None or not self.preview.base_width:
            return
        flags = Qt.WindowType.Dialog | Qt.WindowType.WindowMaximizeButtonHint | Qt.WindowType.WindowCloseButtonHint
        dialog = QDialog(self, flags)
        self.preview_dialog = dialog
        dialog.setWindowTitle(f"查看附件 · {self.current_attachment.original_name}")
        available = self.screen().availableGeometry()
        dialog.resize(min(980, available.width() - 30), min(740, available.height() - 50))
        sizes = self.details_split.sizes()
        layout = QVBoxLayout(dialog)
        layout.addWidget(self.preview_panel)
        self.preview_expand.setText("返回工作台")
        self.update_preview_tooltip()

        def restore_preview():
            self.details_split.insertWidget(1, self.preview_panel)
            self.details_split.setSizes(sizes)
            self.preview_expand.setText("放大查看")
            self.preview_dialog = None
            self.update_preview_tooltip()
            dialog.deleteLater()

        dialog.finished.connect(restore_preview)
        dialog.open()

    def set_page_controls(self, count):
        self.page_count = count
        self.previous.setEnabled(count > 0 and self.page > 0)
        self.next_page.setEnabled(count > self.page + 1)
        self.preview_label.setText(f"第 {self.page + 1} / {count} 页" if count else "")
        self.page_navigation.setVisible(count > 1)

    def load_preview(self):
        if self.current_attachment is None:
            return
        path = self.current_attachment.path
        page = self.page
        previous_path = self.preview_key[0] if self.preview_key else None
        key = (path, page, object())
        self.preview_key = key
        self.preview.message("正在读取附件…")
        if previous_path != path:
            self.preview.set_zoom(None)
        self.set_page_controls(0)

        def show(result):
            if self.preview_key == key:
                png, count = result
                if self.preview.show_page(png):
                    self.set_page_controls(count)
                    self.load_preview_text()

        def failed(message):
            if self.preview_key == key:
                self.preview.message(f"无法预览\n{message}")

        self.run_job(lambda: render_preview(path, page), show, failed, priority=1)

    def load_preview_detail(self):
        key = self.preview_key
        if key is None:
            return
        path, page, _ = key

        def show(result):
            if self.preview_key == key:
                self.preview.show_page(result[0], detailed=True)

        self.run_job(lambda: render_preview(path, page, max_side=PREVIEW_MAX_ZOOM_SIDE), show, lambda _: None, priority=1)

    def open_export(self):
        if not self.need_batch():
            return
        snapshot = self.store.snapshot(self.batch_id)
        dialog = QDialog(self)
        dialog.setWindowTitle("导出预览")
        dialog.resize(820, 570)
        layout = QVBoxLayout(dialog)
        merge = QCheckBox("合并同笔打车发票和行程单")
        layout.addWidget(merge)
        summary = label("", "heading")
        layout.addWidget(summary)
        status = label("", "heading")
        layout.addWidget(status)
        messages = QListWidget()
        messages.setAccessibleName("导出预检问题")
        messages.setWordWrap(True)
        messages.setTextElideMode(Qt.TextElideMode.ElideNone)
        layout.addWidget(messages, 1)
        issue_actions = QHBoxLayout()
        issue_hint = label("预检按已保存的内容生成。", "muted")
        issue_actions.addWidget(issue_hint, 1)
        layout.addLayout(issue_actions)
        layout.addWidget(label("导出文件清单", "heading"))
        files = QTreeWidget()
        files.setAccessibleName("导出文件清单")
        files.setHeaderLabels(["原文件名", "导出后的文件位置"])
        files.setRootIsDecorated(False)
        files.setColumnWidth(0, 270)
        files.header().setStretchLastSection(False)
        layout.addWidget(files, 2)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        current = None
        target = None

        def go_to_issue(item):
            nonlocal target
            if item is not None and item.data(KEY) is not None:
                target = tuple(item.data(KEY))
                dialog.accept()

        def rebuild():
            nonlocal current
            current = build_plan(snapshot, merge_taxi=merge.isChecked(), receipt_threshold_cents=self.threshold())
            summary.setText(f"{current.root_name}  ·  ¥{money(current.total_cents)}")
            blockers = sum(issue.blocking for issue in current.issues)
            notices = len(current.issues) - blockers
            if blockers:
                status.setText(f"暂不能导出 · {blockers} 项需要处理")
                status.setStyleSheet("color: #9c2e22;")
            else:
                status.setText(f"可以导出 · {notices} 项提示" if notices else "预检通过，可以导出")
                status.setStyleSheet("color: #196348;")
            messages.clear()
            for issue in sorted(current.issues, key=lambda issue: not issue.blocking):
                prefix = "需处理" if issue.blocking else "提示"
                row = QListWidgetItem(f"{prefix}  ·  {issue.message}")
                row.setData(KEY, issue.target)
                row.setToolTip(issue.message)
                messages.addItem(row)
            has_issues = bool(current.issues)
            messages.setVisible(has_issues)
            locate.setVisible(has_issues)
            issue_hint.setText("预检按已保存的内容生成。" + ("双击问题可返回工作台定位。" if has_issues else ""))
            if has_issues:
                messages.setCurrentRow(0)
            files.clear()
            files.addTopLevelItem(QTreeWidgetItem(["由软件生成", WORKBOOK_NAME]))
            for output in current.files:
                names = [item.original_name for item in output.attachments]
                row = QTreeWidgetItem([" + ".join(names), output.relative_path])
                row.setToolTip(0, "\n".join(names))
                row.setToolTip(1, output.relative_path)
                files.addTopLevelItem(row)
            files.resizeColumnToContents(1)
            folder.setEnabled(not blockers)
            zipped.setEnabled(not blockers)

        def save(as_zip):
            destination = QFileDialog.getExistingDirectory(dialog, "选择导出位置")
            if not destination:
                return
            try:
                output = export_plan(current, Path(destination), as_zip=as_zip, protected_roots=self.protected_roots)
            except (ValueError, OSError) as error:
                self.warn(error)
                return
            dialog.accept()
            show_export_completed(self, output, as_zip=as_zip)

        folder = button("导出文件夹", lambda: save(False), True)
        zipped = button("导出压缩包", lambda: save(True))
        zipped.setToolTip("生成 ZIP 格式的报销包，方便发送")
        locate = button("定位所选问题", lambda: go_to_issue(messages.currentItem()))
        locate.setEnabled(False)
        issue_actions.addWidget(locate)
        messages.currentItemChanged.connect(lambda item: locate.setEnabled(item is not None and item.data(KEY) is not None))
        messages.itemActivated.connect(go_to_issue)
        actions.addStretch()
        actions.addWidget(button("关闭", dialog.reject))
        actions.addWidget(folder)
        actions.addWidget(zipped)
        merge.toggled.connect(rebuild)
        rebuild()
        dialog.exec()
        if target is not None:
            self.locate_export_issue(target)

    def locate_export_issue(self, target):
        self.clear_new_expense()
        self.clear_filters()
        kind, item_id = target
        if kind == "batch":
            self.edit_batch(True)
        elif kind == "trip":
            self.manage_trips(trip_id=item_id)
        else:
            self.refresh(target)

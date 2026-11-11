from datetime import date
from functools import partial
import json
import os
from pathlib import Path
from sqlite3 import Error as DatabaseError

from PySide6.QtCore import QByteArray, QDate, QEvent, QMimeData, QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QFontDatabase, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCalendarWidget, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QSplitter, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .exporter import WORKBOOK_NAME, build_plan, export_plan
from .models import CATEGORIES, EXPENSE_KINDS, KINDS, STATUS_LABELS, Expense, money, parse_cents, voucher_total_cents
from .recognition import PREVIEW_MAX_ZOOM_SIDE, recognize, render_preview

MIME = "application/x-reimbursement-items"
KEY = Qt.ItemDataRole.UserRole
PROJECT_STATUS_LABELS = {**STATUS_LABELS, "archived": "仅附材料"}

STYLE = """
QMainWindow, QWidget#workspace { background: #f4f6f9; color: #203048; }
QWidget { font-size: 13px; }
QDialog { background: #f4f6f9; }
QLabel { background: transparent; color: #203048; }
QLabel#headline { font-size: 22px; font-weight: 700; color: #142640; }
QLabel#heading { font-size: 16px; font-weight: 650; color: #1e3551; }
QLabel#total { font-size: 22px; font-weight: 700; color: #1c4873; }
QLabel#laneTotal { font-size: 15px; font-weight: 600; color: #1c4873; }
QLabel#sectionTitle { font-weight: 600; color: #1e3551; }
QLabel#muted { color: #4a6078; }
QFrame#panel { background: #ffffff; border: 1px solid #dbe3ed; border-radius: 9px; }
QFrame#tripCard { background: #edf4fc; border: 1px solid #cbdced; border-radius: 6px; }
QTreeWidget#trips { background: white; border: 0; color: #203048; }
QTreeWidget#trips::item { padding: 4px; }
QTreeWidget#trips::item:selected { background: #dcecff; color: #183952; }
QTreeWidget#trips QHeaderView::section { background: #f4f7fb; border: 0; padding: 4px; color: #4a6078; }
QPushButton, QComboBox, QLineEdit {
    background: #fff; color: #1e3551; border: 1px solid #ccd8e6;
    border-radius: 5px; padding: 5px 9px; min-height: 20px;
}
QPushButton:hover { background: #eef4fa; border-color: #7f9dbb; }
QPushButton[major="true"] { font-size: 14px; padding: 8px 12px; min-height: 22px; }
QPushButton:focus, QComboBox:focus, QLineEdit:focus { border: 1px solid #4274a4; }
QPushButton:disabled { color: #6f8195; background: #edf1f6; }
QPushButton#primary { color: #fff; background: #1c4873; border-color: #1c4873; font-weight: 600; }
QPushButton#primary:hover { background: #255d90; }
QPushButton#primary:disabled { color: #6f8195; background: #edf1f6; border-color: #ccd8e6; }
QListWidget { background: #fff; color: #203048; border: 0; outline: none; }
QListWidget::item { padding: 7px; border-bottom: 1px solid #e7ecf2; }
QListWidget::item:selected { background: #dcecff; color: #183952; }
QTreeWidget#lane { background: #fff; color: #203048; border: 0; outline: none; }
QTreeWidget#lane::item { padding: 6px 3px; border-bottom: 1px solid #e7ecf2; }
QTreeWidget#lane::item:selected { background: #dcecff; color: #183952; }
QScrollArea { border: 0; background: #fff; }
QWidget#formContent { background: #fff; }
QLabel#previewImage { background: #f4f6f9; color: #617187; padding: 8px; }
QMenu { background: #fff; color: #203048; border: 1px solid #ccd8e6; padding: 4px; }
QMenu::item { padding: 8px 20px; }
QMenu::item:selected { background: #e5f0fc; }
QMenu::item:disabled { color: #788797; }
QMenu::separator { height: 1px; background: #e7ecf2; margin: 4px 8px; }
QStatusBar { color: #617187; background: #f4f6f9; }
QTabWidget#details::pane { border: 0; border-top: 1px solid #dbe3ed; }
QTabWidget#details QTabBar::tab {
    background: #f3f6fa; color: #4a6078; padding: 6px 15px; margin-right: 4px;
    border-top-left-radius: 5px; border-top-right-radius: 5px;
}
QTabWidget#details QTabBar::tab:selected {
    background: #e5f0fc; color: #1c4873; border-bottom: 2px solid #4274a4; font-weight: 600;
}
QFrame#previewRule { color: #dbe3ed; }
QFrame#projectEditor { border: 3px solid transparent; border-radius: 7px; }
QFrame#projectEditor[creating="true"] { border-color: #3275b8; }
QLabel#entryHint { color: #1c4873; background: #eaf3ff; padding: 5px; border-radius: 4px; }
QWidget#recognitionDetail { background: #f4f7fb; border-radius: 5px; }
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


class NoWheelComboBox(QComboBox):
    def wheelEvent(self, event):
        event.ignore()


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

    def __init__(self, value=""):
        super().__init__()
        self.calendar_dialog = None
        self.entry = edit(value, "YYYY-MM-DD")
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
        if event.mimeData().hasUrls() or event.mimeData().hasFormat(MIME):
            if not self.viewport().styleSheet():
                self.viewport().setStyleSheet("background-color: #eaf4ff;")
            event.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dragLeaveEvent(self, event):
        self.viewport().setStyleSheet("")
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.viewport().setStyleSheet("")
        row = self.itemAt(event.position().toPoint())
        if row is not None and row.parent() is not None:
            row = row.parent()
        target = row.data(0, KEY) if row is not None else None
        mime = event.mimeData()
        if mime.hasUrls():
            files = [Path(url.toLocalFile()) for url in mime.urls() if url.isLocalFile()]
            self.dropped_files.emit(self.category, files, target)
        elif mime.hasFormat(MIME):
            keys = json.loads(bytes(mime.data(MIME)))
            self.dropped_items.emit(self.category, keys, target)
        else:
            return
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


class Preview(QScrollArea):
    zoom_changed = Signal()
    detail_requested = Signal()
    expand_requested = Signal()
    MIN_ZOOM = 0.05
    MAX_ZOOM = 2.0

    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.image = QLabel(objectName="previewImage")
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setWordWrap(True)
        self.setWidget(self.image)
        self.image.installEventFilter(self)
        self.viewport().installEventFilter(self)
        self.setToolTip("双击预览放大查看")
        self.pixmap = QPixmap()
        self.base_width = 0
        self.zoom = None
        self.detail_pending = False
        self.setMinimumHeight(80)

    def eventFilter(self, watched, event):
        if (watched in (self.image, self.viewport()) and event.type() == QEvent.Type.MouseButtonDblClick
                and event.button() == Qt.MouseButton.LeftButton and self.base_width):
            self.expand_requested.emit()
            return True
        return super().eventFilter(watched, event)

    def message(self, text):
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
        available = self.width() - self.verticalScrollBar().sizeHint().width() - 12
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
            self.image.setMinimumSize(scaled.size())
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
        self.jobs = set()
        self.ocr_jobs = {}
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.stopping = False
        self.preview_key = None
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
        title.addWidget(label("报销整理", "headline"))
        title.addStretch()
        title.addWidget(label("批次", "muted"))
        self.batch_picker = NoWheelComboBox()
        self.batch_picker.setMinimumWidth(200)
        self.batch_picker.setMaximumWidth(400)
        self.batch_picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.batch_picker.setAccessibleName("选择报销批次")
        self.batch_picker.setPlaceholderText("请先新建批次")
        self.batch_picker.currentIndexChanged.connect(self.choose_batch)
        title.addWidget(self.batch_picker, 1)
        title.addWidget(button("新建批次", self.edit_batch, large=True))
        more = QPushButton("更多")
        menu = QMenu(more)
        self.edit_batch_action = menu.addAction("编辑当前批次", lambda: self.edit_batch(True))
        self.trips_action = menu.addAction("管理差旅行程", self.manage_trips)
        self.recognize_batch_action = menu.addAction("重新识别本批附件", self.recognize_batch)
        menu.addSeparator()
        menu.addAction("补件提示设置", self.edit_settings)
        menu.addAction("使用说明与快捷键", self.show_help)
        menu.addSeparator()
        self.delete_batch_action = menu.addAction("删除当前批次…", self.delete_batch)
        more.setMenu(menu)
        title.addWidget(more)
        self.export_button = button("预览并导出", self.open_export, True)
        self.export_button.setToolTip("导出整个批次已保存的内容，不受搜索和筛选影响；可选文件夹或 ZIP 压缩包")
        title.addWidget(self.export_button)
        layout.addLayout(title)

        overview = QFrame(objectName="panel")
        overview_layout = QHBoxLayout(overview)
        overview_layout.setContentsMargins(14, 10, 14, 10)
        overview_layout.addWidget(label("已计入合计", "muted"))
        self.summary = label("", "total")
        self.summary.setWordWrap(False)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        overview_layout.addWidget(self.summary)
        overview_layout.addStretch()
        self.progress_label = label("", "muted")
        self.progress_label.setWordWrap(False)
        overview_layout.addWidget(self.progress_label)
        layout.addWidget(overview)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(10)
        layout.addWidget(split, 1)
        board = QWidget()
        board_layout = QVBoxLayout(board)
        board_layout.setContentsMargins(0, 0, 0, 0)
        board_layout.setSpacing(8)
        filters = QHBoxLayout()
        self.search = edit("", "搜索项目或附件  ·  Ctrl+F")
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
        self.trip_overview = QFrame(objectName="panel")
        trip_layout = QVBoxLayout(self.trip_overview)
        trip_layout.setContentsMargins(10, 6, 10, 6)
        trip_header = QHBoxLayout()
        self.trip_heading = label("差旅行程", "sectionTitle")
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
            "included": status_icon("√", "#167047"),
            "pending": status_icon("?", "#956000"),
            "unassigned": status_icon("·", "#617187"),
            "archived": status_icon("—", "#546780"),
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
            add_files.setToolTip(f"添加到{category}；选中项目时会直接加入该项目。也可拖入 PDF、JPG、PNG。")
            self.import_buttons.append(add_files)
            lane_layout.addWidget(add_files)
            columns.addWidget(frame, 1)
            self.lanes[category] = lane
            self.lane_labels[category] = heading
        board_layout.addLayout(columns, 1)

        actions = QHBoxLayout()
        self.selection_hint = label("", "muted")
        board_layout.addWidget(self.selection_hint)
        self.new_expense_button = button("新建报销项目", self.new_expense, True)
        self.join_expense_button = button("加入已有项目", partial(self.group_selected, existing=True), large=True)
        actions.addWidget(self.new_expense_button)
        actions.addWidget(self.join_expense_button)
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
        self.detail_status = label("", "muted")
        self.detail_status.setWordWrap(False)
        context.addWidget(self.detail_title, 1)
        context.addWidget(self.detail_status)
        inspector_layout.addLayout(context)
        self.detail_tabs = QTabWidget(objectName="details")
        self.detail_tabs.setMinimumHeight(150)
        self.detail_tabs.setAccessibleName("报销详情")
        self.project_scroll, self.project_form = detail_form()
        self.attachment_scroll, self.attachment_layout = detail_form()
        self.detail_tabs.addTab(self.project_scroll, "项目")
        self.detail_tabs.addTab(self.attachment_scroll, "附件")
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
        preview_layout.addWidget(self.preview, 1)
        self.preview.zoom_changed.connect(self.update_zoom_controls)
        self.preview.detail_requested.connect(self.load_preview_detail)
        self.preview.expand_requested.connect(self.toggle_preview)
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
        self.statusBar().showMessage("材料保存在本机  ·  导出生成副本")
        self.reload_batches()

    def notify(self, text):
        self.statusBar().showMessage(text, 7000)

    def warn(self, text):
        QMessageBox.warning(self, "报销整理", str(text))

    def show_help(self):
        QMessageBox.information(self, "怎样整理报销", (
            "1. 新建批次：填写报销人、单位和提交日期。\n\n"
            "2. 添加附件：把发票、行程单等拖入相应分类。\n"
            "一笔支出就是一个「报销项目」，可以包含多份附件。\n"
            "按住 Ctrl 选中同一笔支出的附件，再点「新建报销项目」。\n\n"
            "3. 核对项目：填写名称、发生日期和申报金额，点「确认并计入」。\n"
            "「保存待核对」暂不计金额。支付记录等补充文件放在对应项目的附件中，\n"
            "可将附件用途设为「补充材料（不计金额）」。\n\n"
            "差旅行程：一个批次可有多个行程，在看板上方双击即可编辑名称和日期。\n\n"
            "4. 预览并导出：先保存修改，再检查材料并导出报销包。\n\n"
            "Ctrl+F 搜索 · Ctrl+单击多选 · Del 删除所选\n"
            "拖到项目上可加入附件；拖回分类空白处可移出项目。\n"
            "双击原件预览可放大，按 Esc 返回。\n"
            "删除历史批次：先选择批次，再点「更多 → 删除当前批次」。"
        ))

    def focus_search(self):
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
                message = "拖入 PDF 或图片\n也可点下方「添加附件」"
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
        self.batch_id = self.batch_picker.currentData()
        self.selected = None
        self.clear_new_expense()
        self.clear_filters()
        self.refresh()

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
        self.notify("行程已保存，关联项目和附件保持不变。")

    def refresh_trip_overview(self):
        selected = self.trip_list.currentItem()
        selected_id = selected.data(0, KEY) if selected else None
        trips = self.snapshot.trips if self.snapshot else ()
        if selected_id is None and trips:
            selected_id = trips[0].id
        self.trip_list.blockSignals(True)
        self.trip_list.clear()
        self.trip_heading.setText(f"差旅行程 · {len(trips)} 个" if trips else "差旅行程 · 可添加多个")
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
        if self.snapshot is None:
            progress = "先新建批次，再添加报销材料"
        elif not expenses and not attachments:
            progress = "批次已就绪，可以添加附件"
        else:
            progress = f"待整理附件 {ungrouped} 份  ·  待核对项目 {pending} 笔"
        self.progress_label.setText(progress)
        self.progress_label.setToolTip("待整理附件：尚未归入项目或行程。待核对项目：保存后尚未确认，暂不计入合计。")
        self.export_button.setEnabled(bool(expenses or attachments))
        self.edit_batch_action.setEnabled(self.batch_id is not None)
        self.delete_batch_action.setEnabled(self.batch_id is not None)
        self.trips_action.setEnabled(self.batch_id is not None)
        self.recognize_batch_action.setEnabled(bool(attachments))
        self.batch_picker.setEnabled(self.batch_id is not None)
        for control in self.import_buttons:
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
                    suffix = "待整理 · 请归入报销项目" if item.trip_id is None else f"随行程导出 · {trips.get(item.trip_id, '')}"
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

    def pick_files(self, category):
        if not self.need_batch():
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择附件", "", "报销附件 (*.pdf *.jpg *.jpeg *.png)")
        target = self.selected if self.category == category and self.selected in self.selected_keys() else None
        if paths:
            self.import_files(category, [Path(path) for path in paths], target)

    def import_files(self, category, paths, target):
        if not paths or not self.need_batch():
            return
        expense_id = self.target_expense_id(target)
        added, duplicates, failures = [], [], []
        for path in paths:
            try:
                item, created = self.store.import_file(self.batch_id, category, path, expense_id)
            except (ValueError, OSError) as error:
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
            for item in added:
                self.queue_ocr(item)
        self.notify(f"已导入 {len(added)} 份，重复 {len(duplicates)} 份。")
        if duplicates:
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
        can_join = self.snapshot is not None and self.new_expense_draft is None and any(
            item.category == self.category for item in self.snapshot.expenses
        )
        self.join_expense_button.setEnabled(bool(can_join and self.selected_unassigned_materials()))
        self.new_expense_button.setEnabled(self.batch_id is not None and self.new_expense_draft is None)
        keys = self.selected_keys()
        self.delete_button.setEnabled(bool(keys))
        unassigned = self.selected_unassigned_materials()
        if self.new_expense_draft is not None:
            hint = "在右侧填写项目，保存后完成新建"
        elif unassigned:
            hint = f"已选 {len(unassigned)} 份待整理附件，可新建或加入项目"
        elif keys:
            hint = f"已选 {len(keys)} 项 · 在右侧核对详情"
        else:
            hint = "一笔支出 = 一个报销项目 · 按 Ctrl 可多选附件"
        self.selection_hint.setText(hint)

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
            if self.batch_id == item.batch_id and self.update_amount_preview:
                self.update_amount_preview()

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
        self.prefill_voucher = None
        self.voucher_drafts = {}
        self.expense_inputs = None
        self.update_amount_preview = None
        self.preview_key = None
        self.preview.message("选中附件后，在这里查看原件")
        self.set_page_controls(0)
        self.detail_title.setText("报销详情")
        self.detail_status.clear()
        draft = self.new_expense_draft
        self.form_panel.setProperty("creating", draft is not None)
        self.form_panel.style().unpolish(self.form_panel)
        self.form_panel.style().polish(self.form_panel)
        self.form_panel.update()
        self.entry_hint.setVisible(draft is not None)
        if self.snapshot is None or (self.selected is None and draft is None):
            self.preview_panel.setVisible(False)
            self.detail_tabs.setTabVisible(0, True)
            self.detail_tabs.setTabVisible(1, False)
            self.detail_tabs.setTabText(0, "开始使用")
            self.detail_title.setText("整理好材料，轻松报销")
            for title, description in (
                ("1  新建批次", "同一次提交的报销材料，放在一个批次里。"),
                ("2  添加附件，归入项目", "一笔支出建一个项目；对应的发票、行程单放在一起。"),
                ("3  核对金额，预览导出", "确认后的项目才计入合计。导出前会检查材料。"),
            ):
                self.project_form.addWidget(label(title, "sectionTitle"))
                self.project_form.addWidget(label(description, "muted"))
                self.project_form.addSpacing(12)
            if self.snapshot is None:
                self.project_form.addWidget(button("新建第一个批次", self.edit_batch, True))
            else:
                self.project_form.addWidget(label("点击左侧项目或附件，即可开始核对。", "muted"))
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
                self.detail_status.setText(PROJECT_STATUS_LABELS[expense.status])
            self.expense_form(expense, items)
        else:
            self.detail_title.setText("附件")
            self.detail_status.setText("随行程导出" if item and item.trip_id is not None else "待整理")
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

    def expense_suggestion(self, items):
        invoices = [item for item in items if "发票" == self.voucher_draft(item)["kind"]]
        primary = invoices if invoices else items
        if len(primary) != 1:
            return "", ""
        result = primary[0].recognition or {}
        return result.get("title") or "", result.get("expense_date") or ""

    def expense_vouchers(self, items):
        ids = {item.id for item in items}
        vouchers = {}
        for item in self.snapshot.attachments:
            if item.id not in ids:
                continue
            if self.current_attachment is not None and self.current_attachment.id == item.id and self.capture_voucher:
                draft = self.capture_voucher()
            else:
                draft = self.voucher_draft(item, self.voucher_drafts.get(item.id))
            vouchers[item.id] = self.voucher_fields(draft)
            vouchers[item.id]["trip_id"] = None
        return vouchers

    def expense_form(self, expense, items):
        box = QWidget()
        fields = QFormLayout(box)
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        hint_title, hint_day = self.expense_suggestion(items) if expense.status == "pending" else ("", "")
        mode = expense.amount_mode
        if mode == "legacy" and expense.amount_cents is None:
            mode = "vouchers"
        new = expense.id == 0
        self.expense_inputs = (
            edit(expense.title or hint_title, "例：购物、住宿 2 晚"),
            DateField(expense.date or hint_day),
            edit(money(expense.amount_cents), "本笔实际申报金额"),
        )
        title, day, amount = self.expense_inputs
        kind = choices([("请选择", "")] + [(value, value) for value in EXPENSE_KINDS], expense.kind)
        trip = choices([("选择行程", None)] + [(item.name, item.id) for item in self.snapshot.trips], expense.trip_id)
        notes = edit(expense.notes, "日期来源、申报差异或分摊说明")
        fields.addRow("项目名称", title)
        fields.addRow("发生日期", day)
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
                total = voucher_total_cents(self.expense_vouchers(items).values())
            except ValueError:
                total = None
            if mode == "vouchers":
                amount.setText(money(total))
            use_total.setEnabled(total is not None)
            keep_amount.hide()
            if total is None:
                amount_note.setText("附件金额待核，可手动填写申报金额。" if items else "可手动填写申报金额。")
                return
            try:
                claim = parse_cents(amount.text())
            except ValueError:
                claim = None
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
        optional = QWidget()
        optional_fields = QFormLayout(optional)
        optional_fields.setContentsMargins(0, 0, 0, 0)
        optional_fields.addRow("支出类型", kind)
        optional_fields.addRow("备注说明", notes)
        extra = QPushButton("更多信息（选填）")
        extra.setCheckable(True)
        extra.setChecked(bool(expense.kind or expense.notes))
        optional.setVisible(extra.isChecked())
        extra.toggled.connect(optional.setVisible)
        self.project_form.addWidget(extra, alignment=Qt.AlignmentFlag.AlignLeft)
        self.project_form.addWidget(optional)

        def save(status):
            try:
                trip_id = trip.currentData() if expense.category == "差旅" else None
                if expense.category == "差旅" and status == "included" and trip_id is None:
                    raise ValueError("请为这个差旅项目选择或新建行程。")
                active_id = self.current_attachment.id if self.current_attachment else None
                vouchers = self.expense_vouchers(items)
                cents = voucher_total_cents(vouchers.values()) if mode == "vouchers" else parse_cents(amount.text())
                if status == "included" and cents is None:
                    raise ValueError("请核对附件金额，或手动填写本项目的申报金额。")
                fields_to_save = dict(
                    title=title.text(), date=day.text(), amount_cents=cents, amount_mode=mode,
                    kind=kind.currentData(), trip_id=trip_id, notes=notes.text(), status=status,
                )
                if new:
                    saved = self.store.create_expense_with_vouchers(
                        self.batch_id, expense.category, vouchers, **fields_to_save,
                    )
                else:
                    saved = self.store.save_expense_with_vouchers(expense.id, vouchers, **fields_to_save)
            except (ValueError, OSError) as error:
                self.warn(error)
                return
            self.clear_new_expense()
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
                title, day, _ = self.expense_inputs
                if not title.text() and result.get("title"):
                    title.setText(result["title"])
                if not day.text() and result.get("expense_date"):
                    day.setText(result["expense_date"])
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
        self.preview.setToolTip("双击预览或按 Esc 返回工作台")

        def restore_preview():
            self.details_split.insertWidget(1, self.preview_panel)
            self.details_split.setSizes(sizes)
            self.preview_expand.setText("放大查看")
            self.preview.setToolTip("双击预览放大查看")
            self.preview_dialog = None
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
            QMessageBox.information(self, "已导出", str(output))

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

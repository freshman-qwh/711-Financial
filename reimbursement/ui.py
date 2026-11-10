from datetime import date
from functools import partial
import json
import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QMimeData, QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtGui import QDrag, QFont, QFontDatabase, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPushButton,
    QScrollArea, QSplitter, QVBoxLayout, QWidget,
)

from .exporter import build_plan, export_plan
from .models import CATEGORIES, EXPENSE_KINDS, KINDS, STATUS_LABELS, money, parse_cents
from .recognition import recognize, render_preview

MIME = "application/x-reimbursement-items"
KEY = Qt.ItemDataRole.UserRole

STYLE = """
QMainWindow, QWidget#workspace { background: #f4f6f9; color: #203048; }
QWidget { font-size: 13px; }
QLabel#headline { font-size: 24px; font-weight: 700; color: #142640; }
QLabel#heading { font-size: 16px; font-weight: 650; color: #1e3551; }
QLabel#muted { color: #4a6078; }
QFrame#panel { background: #ffffff; border: 1px solid #dbe3ed; border-radius: 9px; }
QPushButton, QComboBox, QLineEdit {
    background: #fff; color: #1e3551; border: 1px solid #ccd8e6;
    border-radius: 5px; padding: 5px 9px; min-height: 20px;
}
QPushButton:hover { background: #eef4fa; border-color: #7f9dbb; }
QPushButton:disabled { color: #6f8195; background: #edf1f6; }
QPushButton#primary { color: #fff; background: #1c4873; border-color: #1c4873; font-weight: 600; }
QPushButton#primary:hover { background: #255d90; }
QListWidget { background: #fff; color: #203048; border: 0; outline: none; }
QListWidget::item { padding: 7px; border-bottom: 1px solid #e7ecf2; }
QListWidget::item:selected { background: #dcecff; color: #183952; }
QScrollArea { border: 0; background: #fff; }
"""


def button(label, action, primary=False):
    item = QPushButton(label)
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


def choices(items, current=None):
    item = QComboBox()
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


class Lane(QListWidget):
    dropped_files = Signal(str, list, object)
    dropped_items = Signal(str, list, object)

    def __init__(self, category):
        super().__init__()
        self.category = category
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setMinimumWidth(143)
        self.setAccessibleName(category + "费用与材料")

    def startDrag(self, supported_actions):
        items = [item.data(KEY) for item in self.selectedItems()]
        if not items:
            return
        mime = QMimeData()
        mime.setData(MIME, QByteArray(json.dumps(items).encode("utf-8")))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasFormat(MIME):
            event.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, event):
        row = self.itemAt(event.position().toPoint())
        target = row.data(KEY) if row else None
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


class Preview(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setWordWrap(True)
        self.setWidget(self.image)
        self.pixmap = QPixmap()
        self.setMinimumHeight(175)

    def message(self, text):
        self.pixmap = QPixmap()
        self.image.setText(text)

    def show_page(self, png):
        self.pixmap.loadFromData(png)
        self.rescale()

    def rescale(self):
        if not self.pixmap.isNull():
            width = min(self.viewport().width() - 12, self.pixmap.width())
            self.image.setPixmap(self.pixmap.scaledToWidth(max(width, 1), Qt.TransformationMode.SmoothTransformation))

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
        self.category = CATEGORIES[0]
        self.lanes = {}
        self.lane_labels = {}
        self.jobs = set()
        self.ocr_jobs = set()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)
        self.stopping = False
        self.preview_key = None
        self.current_attachment = None
        self.write_attachment = None
        self.page = 0
        self.page_count = 0

        self.setWindowTitle("课题组报销整理")
        self.resize(1280, 820)
        self.setMinimumSize(940, 600)
        self.setStyleSheet(STYLE)
        central = QWidget(objectName="workspace")
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 14, 20, 10)

        title = QHBoxLayout()
        title.addWidget(label("报销整理", "headline"))
        title.addWidget(label("本地工作台", "muted"))
        title.addStretch()
        self.summary = label("", "heading")
        self.summary.setWordWrap(False)
        title.addWidget(self.summary)
        title.addWidget(button("预览并导出", self.open_export, True))
        layout.addLayout(title)

        batch_bar = QHBoxLayout()
        batch_bar.addWidget(label("报销批次"))
        self.batch_picker = QComboBox()
        self.batch_picker.setMinimumWidth(260)
        self.batch_picker.currentIndexChanged.connect(self.choose_batch)
        batch_bar.addWidget(self.batch_picker, 1)
        batch_bar.addWidget(button("新建批次", self.edit_batch))
        batch_bar.addWidget(button("编辑批次", lambda: self.edit_batch(True)))
        batch_bar.addWidget(button("行程管理", self.manage_trips))
        batch_bar.addWidget(button("补件提示设置", self.edit_settings))
        layout.addLayout(batch_bar)

        split = QSplitter(Qt.Orientation.Horizontal)
        layout.addWidget(split, 1)
        board = QWidget()
        board_layout = QVBoxLayout(board)
        board_layout.setContentsMargins(0, 2, 3, 0)
        board_layout.addWidget(label("拖到空白处暂存，拖到费用卡补附件。选中多份材料后可归到同一笔。", "muted"))
        columns = QHBoxLayout()
        for category in CATEGORIES:
            frame = QFrame(objectName="panel")
            lane_layout = QVBoxLayout(frame)
            lane_layout.setContentsMargins(9, 9, 9, 6)
            heading = label(category, "heading")
            lane_layout.addWidget(heading)
            lane = Lane(category)
            lane.currentItemChanged.connect(partial(self.pick_item, category))
            lane.dropped_files.connect(self.import_files)
            lane.dropped_items.connect(self.move_items)
            lane_layout.addWidget(lane)
            lane_layout.addWidget(button("添加材料", partial(self.pick_files, category)))
            columns.addWidget(frame, 1)
            self.lanes[category] = lane
            self.lane_labels[category] = heading
        board_layout.addLayout(columns, 1)

        actions = QHBoxLayout()
        actions.addWidget(button("新建费用", self.new_expense))
        actions.addWidget(button("选中归组", self.group_selected))
        actions.addWidget(button("移动分类", self.move_selected))
        actions.addWidget(button("移除选中", self.remove_selected))
        actions.addStretch()
        board_layout.addLayout(actions)
        split.addWidget(board)

        inspector = QFrame(objectName="panel")
        inspector.setMinimumWidth(345)
        inspector_layout = QVBoxLayout(inspector)
        inspector_layout.addWidget(label("凭证与费用", "heading"))
        detail = QScrollArea()
        detail.setWidgetResizable(True)
        self.form_widget = QWidget()
        self.form = QVBoxLayout(self.form_widget)
        self.form.setContentsMargins(2, 0, 2, 2)
        detail.setWidget(self.form_widget)
        self.preview = Preview()
        self.preview_label = label("", "muted")
        navigation = QHBoxLayout()
        self.previous = button("上一页", lambda: self.change_page(-1))
        self.next_page = button("下一页", lambda: self.change_page(1))
        navigation.addWidget(self.previous)
        navigation.addWidget(self.preview_label, 1)
        navigation.addWidget(self.next_page)
        details_split = QSplitter(Qt.Orientation.Vertical)
        details_split.addWidget(detail)
        details_split.addWidget(self.preview)
        details_split.setSizes([355, 215])
        inspector_layout.addWidget(details_split, 1)
        inspector_layout.addLayout(navigation)
        split.addWidget(inspector)
        split.setSizes([760, 430])
        self.statusBar().showMessage("可先新建批次，再拖入 PDF 或图片。")
        self.reload_batches()

    def notify(self, text):
        self.statusBar().showMessage(text, 7000)

    def warn(self, text):
        QMessageBox.warning(self, "报销整理", str(text))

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
        self.pool.clear()
        self.pool.waitForDone()
        super().closeEvent(event)

    def reload_batches(self, select=None):
        self.batch_picker.blockSignals(True)
        self.batch_picker.clear()
        for batch in self.store.list_batches():
            self.batch_picker.addItem(f"{batch.date}  ·  {batch.person}  ·  {batch.unit}", batch.id)
        index = self.batch_picker.findData(select or self.batch_id)
        if index >= 0:
            self.batch_picker.setCurrentIndex(index)
        self.batch_picker.blockSignals(False)
        self.choose_batch()

    def choose_batch(self):
        self.batch_id = self.batch_picker.currentData()
        self.selected = None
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
        day = edit(batch.date if batch else date.today().isoformat(), "YYYY-MM-DD")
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

    def manage_trips(self):
        if not self.need_batch():
            return
        chooser = choices([("新建行程", None)] + [(f"{t.name}  ·  {t.start_date} 至 {t.end_date}", t.id) for t in self.snapshot.trips])
        if not form_dialog(self, "行程管理", [("选择行程", chooser)]).exec():
            return
        trip = next((item for item in self.snapshot.trips if item.id == chooser.currentData()), None)
        name = edit(trip.name if trip else "")
        start = edit(trip.start_date if trip else "", "YYYY-MM-DD")
        end = edit(trip.end_date if trip else "", "YYYY-MM-DD")
        dialog = form_dialog(self, "编辑行程" if trip else "新建行程", [("行程简称", name), ("出发日期", start), ("返回日期", end)])
        while dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                fields = dict(name=name.text(), start_date=start.text(), end_date=end.text())
                if trip:
                    self.store.update_trip(trip.id, **fields)
                else:
                    self.store.create_trip(self.batch_id, **fields)
            except (ValueError, OSError) as error:
                self.warn(error)
                continue
            self.refresh()
            return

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

    def refresh(self, select=None, *, update_details=True):
        self.snapshot = self.store.snapshot(self.batch_id) if self.batch_id is not None else None
        self.selected = select if select is not None else self.selected
        expenses = self.snapshot.expenses if self.snapshot else ()
        attachments = self.snapshot.attachments if self.snapshot else ()
        trips = {trip.id: trip.name for trip in self.snapshot.trips} if self.snapshot else {}
        pending = sum(expense.status == "pending" for expense in expenses)
        pending += sum(item.expense_id is None and item.trip_id is None for item in attachments)
        total = sum(item.amount_cents or 0 for item in expenses if item.status == "included")
        self.summary.setText(f"已计入 ¥{money(total)}  ·  {pending} 项待处理")
        active = False
        for category, lane in self.lanes.items():
            lane.blockSignals(True)
            lane.clear()
            records = [expense for expense in expenses if expense.category == category]
            subtotal = sum(expense.amount_cents or 0 for expense in records if expense.status == "included")
            self.lane_labels[category].setText(f"{category}  ¥{money(subtotal)}")
            for expense in records:
                count = sum(item.expense_id == expense.id for item in attachments)
                trip_name = f"  ·  {trips[expense.trip_id]}" if expense.trip_id in trips else ""
                text = f"{expense.title or '未命名费用'}    {money(expense.amount_cents)}\n{STATUS_LABELS[expense.status]}  ·  {count} 份{trip_name}"
                active |= self.add_row(lane, text, ("expense", expense.id))
            for item in attachments:
                if item.category == category and item.expense_id is None:
                    suffix = "待归组" if item.trip_id is None else f"行程附件 · {trips.get(item.trip_id, '')}"
                    active |= self.add_row(lane, f"{item.original_name}\n{suffix}", ("attachment", item.id))
            lane.blockSignals(False)
        if not active:
            self.selected = None
        if update_details:
            self.refresh_details()

    def add_row(self, lane, text, key):
        item = QListWidgetItem(text)
        item.setData(KEY, key)
        item.setToolTip(text)
        lane.addItem(item)
        if self.selected == key:
            lane.setCurrentItem(item)
            self.category = lane.category
            return True
        return False

    def pick_item(self, category, current, previous):
        if current is None:
            return
        self.category = category
        for name, lane in self.lanes.items():
            if name != category:
                lane.clearSelection()
                lane.setCurrentRow(-1)
        self.selected = tuple(current.data(KEY))
        self.refresh_details()

    def expense(self, expense_id):
        return next((item for item in self.snapshot.expenses if item.id == expense_id), None)

    def pick_files(self, category):
        if not self.need_batch():
            return
        paths, _ = QFileDialog.getOpenFileNames(self, "选择凭证", "", "报销凭证 (*.pdf *.jpg *.jpeg *.png)")
        target = self.selected if self.category == category else None
        if paths:
            self.import_files(category, [Path(path) for path in paths], target)

    def import_files(self, category, paths, target):
        if not paths or not self.need_batch():
            return
        expense_id = target[1] if target and target[0] == "expense" else None
        added, duplicates, failures = [], [], []
        for path in paths:
            try:
                item, created = self.store.import_file(self.batch_id, category, path, expense_id)
            except (ValueError, OSError) as error:
                failures.append(f"{path.name}：{error}")
                continue
            (added if created else duplicates).append(item)
        if added:
            self.refresh(("expense", expense_id) if expense_id else ("attachment", added[0].id))
            for item in added:
                self.queue_ocr(item)
        self.notify(f"已导入 {len(added)} 份，重复 {len(duplicates)} 份。")
        if failures:
            self.warn("部分材料无法导入。\n" + "\n".join(failures))

    def selected_keys(self):
        return [tuple(item.data(KEY)) for item in self.lanes[self.category].selectedItems()]

    def new_expense(self):
        if not self.need_batch():
            return
        category = choices([(value, value) for value in CATEGORIES], self.category)
        if form_dialog(self, "新建费用", [("费用分类", category)]).exec():
            expense = self.store.create_expense(self.batch_id, category.currentData())
            self.refresh(("expense", expense.id))

    def group_selected(self):
        if not self.need_batch():
            return
        selected = self.selected_keys()
        ids = [item_id for kind, item_id in selected if kind == "attachment"]
        if not ids:
            self.notify("在一栏中选中待归组的材料后再操作。")
            return
        cards = [e for e in self.snapshot.expenses if e.category == self.category]
        target = choices([("新建一笔费用", None)] + [(f"{e.title or '未命名费用'}  {money(e.amount_cents)}", e.id) for e in cards])
        if form_dialog(self, "归组材料", [("关联到", target)]).exec():
            try:
                expense_id = target.currentData() or self.store.create_expense(self.batch_id, self.category).id
                for item_id in ids:
                    self.store.update_attachment(item_id, expense_id=expense_id, trip_id=None)
                self.refresh(("expense", expense_id))
            except (ValueError, OSError) as error:
                self.warn(error)

    def move_selected(self):
        keys = self.selected_keys()
        if keys:
            target = choices([(category, category) for category in CATEGORIES], self.category)
            if form_dialog(self, "移动分类", [("移动到", target)]).exec():
                self.move_items(target.currentData(), keys, None)

    def move_items(self, category, keys, target):
        try:
            for kind, item_id in keys:
                if kind == "expense":
                    item = self.expense(item_id)
                    if item and item.category != category:
                        self.store.update_expense(item_id, category=category, trip_id=None)
                else:
                    expense_id = target[1] if target and target[0] == "expense" else None
                    self.store.update_attachment(item_id, category=category, expense_id=expense_id, trip_id=None)
            self.refresh(tuple(target or keys[0]))
        except (ValueError, OSError) as error:
            self.warn(error)
            self.refresh()

    def remove_selected(self):
        keys = self.selected_keys()
        if not keys:
            return
        reply = QMessageBox.question(self, "移除工作台记录", "移除选中的记录？移除费用时，其附件回到待归组。")
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            for kind, item_id in keys:
                if kind == "expense":
                    self.store.delete_expense(item_id)
                else:
                    self.store.remove_attachment(item_id)
        except (ValueError, OSError) as error:
            self.warn(error)
        self.selected = None
        self.refresh()

    def queue_ocr(self, item):
        if item.id in self.ocr_jobs:
            return
        self.ocr_jobs.add(item.id)
        self.notify(f"识别队列中有 {len(self.ocr_jobs)} 份材料。")

        def complete(result):
            self.ocr_jobs.discard(item.id)
            try:
                self.store.update_attachment(item.id, recognition=result)
            except (ValueError, KeyError):
                return
            self.notify(f"识别结果已保存，剩余 {len(self.ocr_jobs)} 份。")
            if self.batch_id == item.batch_id:
                self.snapshot = self.store.snapshot(self.batch_id)
            if self.current_attachment is not None and self.current_attachment.id == item.id:
                self.update_candidates(result)

        self.run_job(
            lambda: recognize(item.path, self.model_dir, is_cancelled=lambda: self.stopping),
            complete,
            lambda message: complete({"warnings": [f"无法识别，可手动填写。{message}"]}),
        )

    def refresh_details(self):
        while self.form.count():
            element = self.form.takeAt(0)
            if element.widget():
                element.widget().deleteLater()
        self.current_attachment = None
        self.write_attachment = None
        self.preview_key = None
        self.preview.message("选择附件以预览原件。")
        self.set_page_controls(0)
        if self.selected is None or self.snapshot is None:
            self.form.addWidget(label("选择一笔费用或一份材料开始核对。", "muted"))
            self.form.addStretch()
            return
        kind, item_id = self.selected
        expense = self.expense(item_id) if kind == "expense" else None
        items = [
            item for item in self.snapshot.attachments
            if (expense and item.expense_id == expense.id) or (kind == "attachment" and item.id == item_id)
        ]
        self.expense_inputs = None
        if expense:
            self.expense_form(expense)
        if items:
            chooser = choices([(item.original_name, item.id) for item in items])
            self.form.addWidget(chooser)
            holder = QWidget()
            self.form.addWidget(holder)
            chooser.currentIndexChanged.connect(
                lambda: self.attachment_form(
                    next(item for item in self.snapshot.attachments if item.id == chooser.currentData()), holder
                )
            )
            self.attachment_form(items[0], holder)
        self.form.addStretch()

    def expense_form(self, expense):
        box = QWidget()
        fields = QFormLayout(box)
        fields.setContentsMargins(0, 0, 0, 0)
        self.expense_inputs = (
            edit(expense.title, "例：住宿 2 晚"),
            edit(expense.date, "YYYY-MM-DD"),
            edit(money(expense.amount_cents), "人民币元"),
        )
        title, day, amount = self.expense_inputs
        kind = choices([("请选择", "")] + [(value, value) for value in EXPENSE_KINDS], expense.kind)
        trip = choices([("选择行程", None)] + [(item.name, item.id) for item in self.snapshot.trips], expense.trip_id)
        notes = edit(expense.notes, "日期来源、申报差异或分摊说明")
        for name, control in [("费用事项", title), ("费用日期", day), ("申报金额", amount), ("费用类型", kind)]:
            fields.addRow(name, control)
        if expense.category == "差旅":
            fields.addRow("所属行程", trip)
        fields.addRow("备注", notes)
        self.form.addWidget(box)

        def save(status):
            try:
                cents = parse_cents(amount.text())
                if self.write_attachment:
                    self.write_attachment()
                self.store.update_expense(
                    expense.id, title=title.text(), date=day.text(), amount_cents=cents,
                    kind=kind.currentData(), trip_id=trip.currentData() if expense.category == "差旅" else None,
                    notes=notes.text(), status=status,
                )
            except (ValueError, OSError) as error:
                self.warn(error)
                return
            self.refresh(("expense", expense.id))
            self.notify(f"已保存 · {STATUS_LABELS[status]}")

        actions = QWidget()
        row = QHBoxLayout(actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(button("保存待核", lambda: save("pending")))
        row.addWidget(button("确认计入", lambda: save("included"), True))
        row.addWidget(button("仅归档", lambda: save("archived")))
        self.form.addWidget(actions)

    def attachment_form(self, item, holder):
        previous = holder.layout()
        if previous:
            while previous.count():
                child = previous.takeAt(0)
                if child.widget():
                    child.widget().deleteLater()
            fields = previous
        else:
            fields = QFormLayout(holder)
            fields.setContentsMargins(0, 0, 0, 0)
        self.current_attachment = item
        self.page = 0
        kind = choices([("请选择", "")] + [(value, value) for value in KINDS], item.kind)
        amount = edit(money(item.amount_cents), "凭证金额，可空")
        number = edit(item.invoice_number, "用于本地查重，可空")
        trip = choices([("暂不关联", None)] + [(t.name, t.id) for t in self.snapshot.trips], item.trip_id)
        fields.addRow("凭证类型", kind)
        fields.addRow("凭证金额", amount)
        fields.addRow("发票号码", number)
        if item.expense_id is None and item.category == "差旅":
            fields.addRow("行程附件", trip)
        self.candidate_label = label("", "muted")
        self.candidate_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        fields.addRow(self.candidate_label)
        self.current_recognition = item.recognition or {}
        self.update_candidates(self.current_recognition)

        def adopt():
            result = self.current_recognition
            type_index = kind.findData(result.get("kind"))
            if type_index >= 0:
                kind.setCurrentIndex(type_index)
            cents = result.get("total_cents")
            if cents is None:
                cents = result.get("paid_cents")
            if cents is not None:
                amount.setText(money(cents))
            if result.get("invoice_number"):
                number.setText(result["invoice_number"])
            if self.expense_inputs:
                title, day, claimed = self.expense_inputs
                if not title.text() and result.get("title"):
                    title.setText(result["title"])
                if not day.text() and result.get("expense_date"):
                    day.setText(result["expense_date"])
                if not claimed.text() and cents is not None:
                    claimed.setText(money(cents))
            self.notify("候选已填入当前表单，可核对后保存。")

        def write():
            self.current_attachment = self.store.update_attachment(
                item.id, kind=kind.currentData(), amount_cents=parse_cents(amount.text()),
                invoice_number=number.text(), trip_id=trip.currentData() if item.expense_id is None else None,
            )

        self.write_attachment = write

        def save():
            try:
                write()
            except (ValueError, OSError) as error:
                self.warn(error)
                return
            self.refresh(update_details=False)
            self.notify("凭证字段已保存。")

        def unlink():
            self.store.update_attachment(item.id, expense_id=None, trip_id=None)
            self.refresh(("attachment", item.id))

        actions = QWidget()
        row = QHBoxLayout(actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(button("重识别", lambda: self.queue_ocr(item)))
        row.addWidget(button("填入候选", adopt))
        row.addWidget(button("保存凭证", save))
        if item.expense_id is not None:
            row.addWidget(button("拆出", unlink))
        fields.addRow(actions)
        self.load_preview()

    def update_candidates(self, result):
        self.current_recognition = result
        evidence = result.get("evidence") or {}
        labels = {
            "expense_date": "费用日期", "invoice_date": "开票日期", "subtotal_cents": "未税",
            "tax_cents": "税额", "total_cents": "价税或合计", "paid_cents": "实付",
        }
        lines = [f"识别候选 · {result.get('kind') or '类型待核'}"] if result else ["识别候选将在此处显示。"]
        for key, name in labels.items():
            value = result.get(key)
            if value is not None and value != "":
                source = evidence.get(key) or {}
                suffix = f"（第 {source['page']} 页）" if source.get("page") else ""
                lines.append(f"{name}  {money(value) if key.endswith('_cents') else value}{suffix}")
        related = self.matching_expenses(result)
        if related:
            lines.append("号码相同，可核对后归组：" + "、".join(related))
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
        return [item.title or "未命名费用" for item in self.snapshot.expenses if item.id in matches]

    def change_page(self, delta):
        if 0 <= self.page + delta < self.page_count:
            self.page += delta
            self.load_preview()

    def set_page_controls(self, count):
        self.page_count = count
        self.previous.setEnabled(count > 0 and self.page > 0)
        self.next_page.setEnabled(count > self.page + 1)
        self.preview_label.setText(f"第 {self.page + 1} / {count} 页" if count else "")

    def load_preview(self):
        if self.current_attachment is None:
            return
        path = self.current_attachment.path
        page = self.page
        key = (path, page)
        self.preview_key = key
        self.preview.message("正在读取凭证…")
        self.set_page_controls(0)

        def show(result):
            if self.preview_key == key:
                png, count = result
                self.preview.show_page(png)
                self.set_page_controls(count)

        def failed(message):
            if self.preview_key == key:
                self.preview.message(f"无法预览\n{message}")

        self.run_job(lambda: render_preview(path, page), show, failed, priority=1)

    def open_export(self):
        if not self.need_batch():
            return
        snapshot = self.store.snapshot(self.batch_id)
        dialog = QDialog(self)
        dialog.setWindowTitle("导出预览")
        dialog.resize(690, 500)
        layout = QVBoxLayout(dialog)
        merge = QCheckBox("合并同笔打车发票和行程单")
        layout.addWidget(merge)
        summary = label("", "heading")
        layout.addWidget(summary)
        messages = QListWidget()
        layout.addWidget(messages, 1)
        tree = QListWidget()
        layout.addWidget(tree, 2)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        current = None

        def rebuild():
            nonlocal current
            current = build_plan(snapshot, merge_taxi=merge.isChecked(), receipt_threshold_cents=self.threshold())
            summary.setText(f"{current.root_name}  ·  ¥{money(current.total_cents)}")
            messages.clear()
            messages.addItems(
                [f"需处理  ·  {error}" for error in current.errors]
                + [f"提示  ·  {warning}" for warning in current.warnings]
                or ["预检通过"]
            )
            tree.clear()
            tree.addItems([str(path) for path in current.paths])
            folder.setEnabled(not current.errors)
            zipped.setEnabled(not current.errors)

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
        zipped = button("导出 ZIP", lambda: save(True))
        actions.addStretch()
        actions.addWidget(folder)
        actions.addWidget(zipped)
        merge.toggled.connect(rebuild)
        rebuild()
        dialog.exec()

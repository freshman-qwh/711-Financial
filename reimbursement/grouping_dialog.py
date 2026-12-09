from collections.abc import Iterable, Mapping

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QTabWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from .grouping import GroupingResult, GroupSuggestion
from .models import Attachment, Trip, money


def _attachment_text(item: Attachment) -> str:
    return f"{item.original_name}（{item.kind or '类型待定'}）"


class GroupingDialog(QDialog):
    """Review and select proposed projects before passing them to the workspace."""

    def __init__(self, result: GroupingResult, trips: Iterable[Trip], parent: QWidget | None = None):
        super().__init__(parent)
        self.suggestions = result.suggestions
        shown_ids = {item.id for suggestion in self.suggestions for item in suggestion.attachments}
        shown_ids.update(item.id for item in result.ungrouped)
        self._duplicate_attachment_ids = result.duplicate_attachment_ids.intersection(shown_ids)
        self.setWindowTitle("智能归组建议")
        self.resize(960, 590)
        self.setMinimumSize(740, 450)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)

        warning_count = sum(not suggestion.default_selected for suggestion in self.suggestions)
        self.summary = QLabel(
            f"扫描 {result.scanned_count} 份待整理附件，生成 {len(self.suggestions)} 笔建议。"
            f"其中 {warning_count} 笔有歧义或疑似重复，另有 {len(result.ungrouped)} 份附件待手动归属。",
            objectName="heading",
        )
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.trip_combo = None
        trips = tuple(trips)
        if trips and any(suggestion.category == "差旅" for suggestion in self.suggestions):
            self.trip_combo = QComboBox()
            self.trip_combo.setAccessibleName("差旅项目默认归属行程")
            self.trip_combo.addItem("暂不指定", None)
            for trip in trips:
                self.trip_combo.addItem(f"{trip.name}（{trip.start_date} 至 {trip.end_date}）", trip.id)
            form = QFormLayout()
            form.addRow("差旅项目默认归属行程", self.trip_combo)
            layout.addLayout(form)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_suggestions(), f"建议项目（{len(self.suggestions)}）")
        if result.ungrouped:
            ungrouped = self._build_ungrouped(result.ungrouped, result.ungrouped_warnings)
            self.tabs.addTab(ungrouped, f"待手动归属（{len(result.ungrouped)}）")
            if not self.suggestions:
                self.tabs.setCurrentWidget(ungrouped)
        layout.addWidget(self.tabs, 1)

        cleanup = QFrame(objectName="duplicateCleanup")
        cleanup.setStyleSheet("QFrame#duplicateCleanup { background: #fff0cf; border-radius: 5px; }")
        cleanup_layout = QVBoxLayout(cleanup)
        cleanup_layout.setContentsMargins(8, 6, 8, 6)
        cleanup_layout.setSpacing(4)
        self.remove_duplicates = QCheckBox("同时从当前批次移除未勾选的重复散页（保留原始文件）")
        cleanup_layout.addWidget(self.remove_duplicates)
        self.cleanup_note = QLabel(objectName="muted")
        self.cleanup_note.setAccessibleName("重复散页清理范围")
        self.cleanup_note.setWordWrap(True)
        cleanup_layout.addWidget(self.cleanup_note)
        cleanup.setVisible(bool(self._duplicate_attachment_ids))
        layout.addWidget(cleanup)

        actions = QHBoxLayout()
        self.safe_select = QPushButton("全选无冲突")
        self.safe_select.setAutoDefault(False)
        self.safe_select.clicked.connect(self._select_safe)
        self.clear_selection = QPushButton("全不选")
        self.clear_selection.setAutoDefault(False)
        self.clear_selection.clicked.connect(self._deselect)
        actions.addWidget(self.safe_select)
        actions.addWidget(self.clear_selection)
        self.selection_status = QLabel()
        self.selection_status.setAccessibleName("已选项目数")
        actions.addWidget(self.selection_status)
        actions.addStretch()

        buttons = QDialogButtonBox()
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.generate_button = buttons.addButton("生成所选项目", QDialogButtonBox.ButtonRole.AcceptRole)
        self.generate_button.setObjectName("primary")
        self.generate_button.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        actions.addWidget(buttons)
        layout.addLayout(actions)
        self.remove_duplicates.toggled.connect(self._update_selection_status)
        self._update_selection_status()

    def _build_suggestions(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 4)
        self.projects = QTreeWidget()
        self.projects.setAccessibleName("建议项目，按空格切换所选项目的勾选状态")
        self.projects.setHeaderLabels(["事项名称", "发生日期", "申报金额", "分类", "包含附件", "配对理由或警告"])
        self.projects.setRootIsDecorated(False)
        self.projects.setAlternatingRowColors(True)
        self.projects.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.projects.setUniformRowHeights(True)
        self.projects.setStyleSheet("QTreeWidget::item { padding: 4px 0px; }")
        for index, width in enumerate((124, 102, 84, 58, 235)):
            self.projects.setColumnWidth(index, width)
        self.projects.header().setStretchLastSection(True)
        layout.addWidget(self.projects, 3)

        self.details = QPlainTextEdit()
        self.details.setAccessibleName("所选建议详情")
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(90)
        self.details.setMaximumHeight(145)
        layout.addWidget(self.details, 1)

        for suggestion in self.suggestions:
            warnings = " · ".join(suggestion.warnings)
            reason = f"需核对 · {warnings}" if warnings else suggestion.reason
            amount = "待核对" if suggestion.amount_cents is None else f"¥{money(suggestion.amount_cents)}"
            attachments = "、".join(_attachment_text(item) for item in suggestion.attachments)
            row = QTreeWidgetItem([suggestion.title, suggestion.date or "待核对", amount,
                                   suggestion.category, attachments, reason])
            row.setCheckState(0, Qt.CheckState.Checked if suggestion.default_selected else Qt.CheckState.Unchecked)
            row.setTextAlignment(2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.setToolTip(0, suggestion.title)
            row.setToolTip(1, suggestion.date_source)
            row.setToolTip(4, "\n".join(_attachment_text(item) for item in suggestion.attachments))
            row.setToolTip(5, "\n".join(filter(None, (suggestion.reason, warnings))))
            if warnings:
                for column in range(row.columnCount()):
                    row.setBackground(column, QColor("#fff0cf"))
                    row.setForeground(column, QColor("#754700"))
            self.projects.addTopLevelItem(row)

        self.projects.currentItemChanged.connect(self._show_details)
        self.projects.itemChanged.connect(self._update_selection_status)
        if self.suggestions:
            self.projects.setCurrentItem(self.projects.topLevelItem(0))
        else:
            self.details.setPlainText("当前没有可生成的建议项目。")
        return page

    @staticmethod
    def _build_ungrouped(attachments: tuple[Attachment, ...], warnings: Mapping[int, str]) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 8, 4, 4)
        hint = QLabel("可返回看板，将这些附件加入相应项目。", objectName="muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        files = QListWidget()
        files.setAccessibleName("待手动归属附件")
        files.setWordWrap(True)
        for attachment in attachments:
            text = f"{_attachment_text(attachment)} · {attachment.category}"
            warning = warnings.get(attachment.id)
            if warning:
                text = f"{text}\n需核对 · {warning}"
            row = QListWidgetItem(text)
            row.setToolTip(text)
            if warning:
                row.setBackground(QColor("#fff0cf"))
                row.setForeground(QColor("#754700"))
            files.addItem(row)
        layout.addWidget(files)
        return page

    def _show_details(self, row: QTreeWidgetItem | None):
        if row is None:
            self.details.clear()
            return
        suggestion = self.suggestions[self.projects.indexOfTopLevelItem(row)]
        metadata = [suggestion.kind, suggestion.date_source]
        details = [" · ".join(filter(None, metadata)), suggestion.reason, *suggestion.warnings,
                   *(_attachment_text(item) for item in suggestion.attachments)]
        self.details.setPlainText("\n".join(filter(None, details)))

    def _set_selection(self, *, include_safe: bool):
        with QSignalBlocker(self.projects):
            for index, suggestion in enumerate(self.suggestions):
                checked = include_safe and suggestion.default_selected
                self.projects.topLevelItem(index).setCheckState(
                    0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
                )
        self._update_selection_status()

    def _select_safe(self):
        self._set_selection(include_safe=True)

    def _deselect(self):
        self._set_selection(include_safe=False)

    def _update_selection_status(self):
        selected = self.selected_suggestions()
        selected_count = len(selected)
        self.selection_status.setText(f"已选 {selected_count} 笔")
        self.clear_selection.setEnabled(selected_count > 0)
        self.safe_select.setEnabled(any(suggestion.default_selected for suggestion in self.suggestions))
        duplicate_count = len(self._unchecked_duplicate_ids(selected))
        self.remove_duplicates.setEnabled(duplicate_count > 0)
        self.cleanup_note.setText(
            f"勾选后将从当前批次移除 {duplicate_count} 份重复散页工作副本，保留磁盘原件，"
            "避免这些散页触发导出预检拦截。" if duplicate_count else "待移除 0 份重复散页。"
        )
        has_cleanup = bool(duplicate_count and self.remove_duplicates.isChecked())
        self.generate_button.setText("移除重复散页" if has_cleanup and not selected else "生成所选项目")
        self.generate_button.setEnabled(bool(selected or has_cleanup))

    def _unchecked_duplicate_ids(self, selected: tuple[GroupSuggestion, ...]) -> frozenset[int]:
        return self._duplicate_attachment_ids.difference(item.id for suggestion in selected for item in suggestion.attachments)

    def duplicate_attachment_ids_to_remove(self) -> frozenset[int]:
        if self.remove_duplicates.isChecked():
            return self._unchecked_duplicate_ids(self.selected_suggestions())
        return frozenset()

    def selected_suggestions(self) -> tuple[GroupSuggestion, ...]:
        return tuple(
            suggestion for index, suggestion in enumerate(self.suggestions)
            if self.projects.topLevelItem(index).checkState(0) == Qt.CheckState.Checked
        )

    def selected_trip_id(self) -> int | None:
        return self.trip_combo.currentData() if self.trip_combo is not None else None

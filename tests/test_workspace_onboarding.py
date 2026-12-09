from contextlib import closing
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QPushButton, QTextBrowser

from reimbursement.smoke import write_pdf
from reimbursement.store import Store
from reimbursement.ui import MainWindow


def test_first_use_guides_user_until_first_project_is_saved(qt, tmp_path, monkeypatch):
    source = tmp_path / "发票.pdf"
    write_pdf(source, 210)
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(source)], ""))

    with closing(Store(tmp_path / "app")) as store:
        window = MainWindow(store, Path("unused"))
        monkeypatch.setattr(window, "queue_ocr", lambda item: None)
        monkeypatch.setattr(window, "warn", lambda text: pytest.fail(str(text)))
        window.resize(940, 600)
        window.show()
        window.activateWindow()
        qt.processEvents()

        def accept_batch_dialog():
            dialog = qt.activeModalWidget()
            form = dialog.layout()
            for row, value in enumerate(("试用人员", "示例课题组")):
                form.itemAt(row, QFormLayout.ItemRole.FieldRole).widget().setText(value)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()

        def click_editor_button(text):
            qt.processEvents()
            button = next(
                button for button in window.action_panel.findChildren(QPushButton)
                if button.isVisible() and button.text() == text
            )
            button.click()

        try:
            assert window.welcome_start.isVisible() and window.welcome_start.hasFocus()
            assert not window.workbench_page.isVisible()
            QTimer.singleShot(0, accept_batch_dialog)
            window.welcome_start.click()
            qt.processEvents()

            assert window.snapshot.batch.person == "试用人员"
            assert window.workbench_page.isVisible() and not window.welcome_start.isVisible()
            assert window.first_steps.isVisible() and "添加附件" in window.first_steps_title.text()

            window.import_buttons[1].click()
            assert len(window.snapshot.attachments) == 1
            assert window.first_steps.isVisible() and "归入" in window.first_steps_title.text()

            window.new_expense_button.click()
            assert not window.first_steps.isVisible() and window.entry_hint.isVisible()
            click_editor_button("取消新建")
            assert window.first_steps.isVisible()

            window.new_expense_button.click()
            window.expense_inputs[0].setText("实验耗材")
            click_editor_button("保存待核对")
            assert [(expense.title, expense.status) for expense in window.snapshot.expenses] == [("实验耗材", "pending")]
            assert not window.first_steps.isVisible() and not window.entry_hint.isVisible()
        finally:
            window.close()


def test_usage_guide_renders_core_actions_in_bold_and_warnings_in_red(qt, tmp_path, monkeypatch):
    with closing(Store(tmp_path / "app")) as store:
        window = MainWindow(store, Path("unused"))
        seen = []

        def inspect(dialog):
            assert dialog.windowTitle() == "使用说明"
            guide = dialog.findChild(QTextBrowser)
            document = guide.document()
            for phrase in ("一个报销项目 = 一笔支出", "「导入文件夹」", "「智能归组」", "「确认并计入」", "「预览并导出」"):
                cursor = document.find(phrase)
                assert not cursor.isNull() and cursor.charFormat().fontWeight() >= QFont.Weight.Bold
            for phrase in ("磁盘原件会保留", "金额和日期请逐笔对照原件", "先完整解压 ZIP", "补充材料（不计金额）"):
                cursor = document.find(phrase)
                assert not cursor.isNull() and cursor.charFormat().foreground().color().name() == "#c62828"
            seen.append(True)
            return QDialog.DialogCode.Rejected

        monkeypatch.setattr(QDialog, "exec", inspect)
        try:
            window.show_help()
            assert seen == [True]
        finally:
            window.close()

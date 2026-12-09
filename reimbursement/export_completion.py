import os
from pathlib import Path
from sys import platform

from PySide6.QtCore import QProcess, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QLineEdit, QVBoxLayout, QWidget


def _select_in_explorer(output: Path) -> bool:
    process = QProcess()
    explorer = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "explorer.exe"
    process.setProgram(str(explorer))
    # Explorer uses a comma-delimited command line. Quote the complete filename, even without spaces.
    process.setNativeArguments(f'/select,"{output}"')
    started, _ = process.startDetached()
    return started


def open_export_location(output: Path, *, as_zip: bool) -> bool:
    output = output.absolute()
    if as_zip and platform == "win32":
        try:
            if output.is_file() and _select_in_explorer(output):
                return True
        except OSError:
            pass  # Still try to open the containing directory.

    directory = output.parent if as_zip else output
    try:
        return directory.is_dir() and QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))
    except OSError:
        return False


class ExportCompletedDialog(QDialog):
    def __init__(self, parent: QWidget | None, output: Path, *, as_zip: bool):
        super().__init__(parent)
        self.output = output
        self.as_zip = as_zip
        self.setWindowTitle("导出完成")
        self.resize(570, 150)

        layout = QVBoxLayout(self)
        heading = "ZIP 压缩包已保存" if as_zip else "导出文件夹已保存"
        layout.addWidget(QLabel(heading, objectName="heading"))
        path = QLineEdit(str(output))
        path.setAccessibleName("导出路径")
        path.setReadOnly(True)
        path.setToolTip(str(output))
        layout.addWidget(path)

        self.error = QLabel("无法打开导出位置，可复制上方路径后手动打开。")
        self.error.setAccessibleName("打开导出位置失败")
        self.error.setStyleSheet("color: #9c2e22;")
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)

        buttons = QDialogButtonBox()
        buttons.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
        self.open_button = buttons.addButton("打开导出位置", QDialogButtonBox.ButtonRole.ActionRole)
        self.open_button.setObjectName("primary")
        self.open_button.setDefault(True)
        self.open_button.clicked.connect(self._open_location)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _open_location(self):
        if open_export_location(self.output, as_zip=self.as_zip):
            self.accept()
        else:
            self.error.show()


def show_export_completed(parent: QWidget, output: Path, *, as_zip: bool) -> None:
    dialog = ExportCompletedDialog(parent, output, as_zip=as_zip)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()

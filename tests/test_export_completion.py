from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QDialog, QLineEdit

from reimbursement import export_completion


def record_desktop_service(monkeypatch, *, result=True):
    requests = []

    def open_url(url):
        requests.append(url)
        return result

    monkeypatch.setattr(export_completion, "QDesktopServices", SimpleNamespace(openUrl=open_url))
    return requests


def test_folder_export_opens_the_result_directory(qt, tmp_path, monkeypatch):
    output = tmp_path / "报销 导出, 文件夹"
    output.mkdir()
    requests = record_desktop_service(monkeypatch)

    assert export_completion.open_export_location(output, as_zip=False)
    assert [url.toLocalFile() for url in requests] == [output.as_posix()]


@pytest.mark.parametrize("filename", ["报销 材料.zip", "报销,材料.zip", "报销 & 归档,12月.zip"])
def test_windows_zip_quotes_complete_path_for_explorer(qt, tmp_path, monkeypatch, filename):
    output = tmp_path / filename
    output.touch()
    requests = record_desktop_service(monkeypatch)
    monkeypatch.setattr(export_completion, "platform", "win32")
    windows = tmp_path / "Windows"
    monkeypatch.setenv("SystemRoot", str(windows))
    commands = []

    class ExplorerProcess:
        def setProgram(self, program):
            self.program = program

        def setNativeArguments(self, arguments):
            self.arguments = arguments

        def startDetached(self):
            commands.append((self.program, self.arguments))
            return True, 1234

    monkeypatch.setattr(export_completion, "QProcess", ExplorerProcess)

    assert export_completion.open_export_location(output, as_zip=True)
    assert commands == [(str(windows / "explorer.exe"), f'/select,"{output}"')]
    assert requests == []


@pytest.mark.parametrize("mode", ["non_windows", "launch_rejected", "launch_error", "missing_zip"])
def test_zip_open_falls_back_to_its_containing_folder(qt, tmp_path, monkeypatch, mode):
    output = tmp_path / "归档.zip"
    if mode != "missing_zip":
        output.touch()
    requests = record_desktop_service(monkeypatch)
    monkeypatch.setattr(export_completion, "platform", "linux" if mode == "non_windows" else "win32")
    attempts = []

    def select(path):
        attempts.append(path)
        if mode == "launch_error":
            raise OSError("failed to start file manager")
        return False

    monkeypatch.setattr(export_completion, "_select_in_explorer", select)

    assert export_completion.open_export_location(output, as_zip=True)
    assert [url.toLocalFile() for url in requests] == [tmp_path.as_posix()]
    assert attempts == ([output] if mode in ("launch_rejected", "launch_error") else [])


def test_folder_open_reports_missing_directory_or_desktop_service_failure(qt, tmp_path, monkeypatch):
    requests = record_desktop_service(monkeypatch, result=False)
    assert not export_completion.open_export_location(tmp_path / "missing", as_zip=False)
    assert requests == []
    assert not export_completion.open_export_location(tmp_path, as_zip=False)
    assert [url.toLocalFile() for url in requests] == [tmp_path.as_posix()]


def test_completion_dialog_keeps_copyable_path_and_allows_retry_after_failure(qt, tmp_path, monkeypatch):
    output = tmp_path / "报销记录.zip"
    attempts = []

    def open_location(path, *, as_zip):
        attempts.append((path, as_zip))
        return len(attempts) > 1

    monkeypatch.setattr(export_completion, "open_export_location", open_location)
    dialog = export_completion.ExportCompletedDialog(None, output, as_zip=True)
    try:
        path = dialog.findChild(QLineEdit)
        assert path.text() == str(output) and path.isReadOnly()
        assert dialog.error.isHidden()
        assert dialog.open_button.text() == "打开导出位置"

        dialog.open_button.click()
        assert not dialog.error.isHidden()
        assert "无法打开导出位置" in dialog.error.text()
        assert dialog.result() != QDialog.DialogCode.Accepted

        dialog.open_button.click()
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert attempts == [(output, True), (output, True)]
    finally:
        dialog.close()
        dialog.deleteLater()
        qt.sendPostedEvents(None, QEvent.Type.DeferredDelete)

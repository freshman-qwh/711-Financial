import os
from pathlib import Path
import subprocess
import sys


def test_normal_entry_opens_and_releases_session_lock(tmp_path):
    project = Path(__file__).resolve().parents[1]
    data_dir = tmp_path / "startup"
    environment = os.environ.copy()
    environment["QT_QPA_PLATFORM"] = "offscreen"
    environment["LAB_REIMBURSEMENT_DATA_DIR"] = str(data_dir)
    script = """
from PySide6.QtCore import QTimer
from reimbursement.ui import MainWindow
import main

original_show = MainWindow.show

def show_then_close(window):
    original_show(window)
    assert window.isVisible()
    QTimer.singleShot(0, window.close)

MainWindow.show = show_then_close
raise SystemExit(main.main())
"""
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=project, env=environment,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert data_dir.is_dir()
    assert not (data_dir / "session.lock").exists()

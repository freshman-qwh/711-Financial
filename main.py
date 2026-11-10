import argparse
import json
import os
from pathlib import Path
import sys

from PySide6.QtCore import QLockFile, QStandardPaths
from PySide6.QtWidgets import QApplication, QMessageBox


def resources():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def sample_roots():
    executable = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
    project = next((parent for parent in executable.parents if parent.name == "reimbursement-tool"), None)
    if project is None or not (project.parent / "报销材料整理建议及参考模板").is_dir():
        return ()
    return tuple(path for path in project.parent.iterdir() if path.is_dir() and path != project)


def main():
    parser = argparse.ArgumentParser(description="课题组报销整理")
    parser.add_argument("--self-test", type=Path, metavar="RESULT_JSON")
    arguments = parser.parse_args()
    model_dir = resources() / "models"
    if arguments.self_test:
        import traceback

        from reimbursement.smoke import run_smoke

        try:
            result = run_smoke(model_dir, arguments.self_test.resolve().parent)
        except Exception:
            result = {"ok": False, "error": traceback.format_exc()}
        arguments.self_test.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0 if result["ok"] else 1

    app = QApplication(sys.argv)
    app.setApplicationName("LabReimbursement")
    app.setApplicationDisplayName("课题组报销整理")
    from reimbursement.store import Store
    from reimbursement.ui import MainWindow

    data_dir = Path(
        os.environ.get("LAB_REIMBURSEMENT_DATA_DIR")
        or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    )
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        QMessageBox.critical(None, "无法启动", str(error))
        return 1
    lock = QLockFile(str(data_dir / "session.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() == QLockFile.LockError.LockFailedError:
            QMessageBox.information(None, "报销整理", "工作台已经打开，请切换到现有窗口。")
        else:
            QMessageBox.critical(None, "无法启动", f"无法写入工作台锁文件。\n{data_dir}")
        return 1
    try:
        store = Store(data_dir)
        try:
            window = MainWindow(store, model_dir, sample_roots())
            window.show()
            return app.exec()
        finally:
            store.close()
    finally:
        lock.unlock()


if __name__ == "__main__":
    raise SystemExit(main())

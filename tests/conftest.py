import os

import pytest


@pytest.fixture(scope="session")
def qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication(["reimbursement-tests"])

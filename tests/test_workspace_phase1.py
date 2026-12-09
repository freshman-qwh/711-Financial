from pathlib import Path

import pytest
from PySide6.QtWidgets import QComboBox, QLabel, QPushButton

from reimbursement.exporter import build_plan
from reimbursement.smoke import write_pdf
from reimbursement.store import Store
from reimbursement.ui import MainWindow, ProjectExportPreview


@pytest.fixture
def workspace(qt, tmp_path):
    store = Store(tmp_path / "app")
    batch = store.create_batch("测试人", "测试组", "2026-11-10")
    window = MainWindow(store, Path("unused"))
    try:
        window.reload_batches(batch.id)
        yield store, batch, window
    finally:
        window.close()
        store.close()


def add_pdf(store, batch, root, name, marker, *, expense_id=None, recognition=None):
    source = root / name
    write_pdf(source, marker)
    item, _ = store.import_file(batch.id, "日常", source, expense_id)
    return store.update_attachment(item.id, recognition=recognition) if recognition else item


def project_field(window, widget, name):
    return next(item for item in window.project_scroll.findChildren(widget) if item.accessibleName() == name)


def test_grouped_ride_preview_uses_business_date_and_same_names_as_export(workspace, tmp_path):
    store, batch, window = workspace
    first = store.create_expense(batch.id, "日常", title="打车", date="2026-10-21",
                                 amount_cents=9200, status="included")
    add_pdf(store, batch, tmp_path, "前一笔.pdf", 9200, expense_id=first.id)
    invoice = add_pdf(store, batch, tmp_path, "电子发票.pdf", 8320, recognition={
        "kind": "发票", "title": "打车", "invoice_date": "2026-10-25", "total_cents": 8320,
        "invoice_number": "1234567890",
    })
    itinerary = add_pdf(store, batch, tmp_path, "乘车记录.pdf", 8321, recognition={
        "kind": "行程单", "title": "打车", "expense_date": "2026-10-21",
        "evidence": {"expense_date": {"page": 1, "text": "乘车日期 2026-10-21"}},
    })
    window.refresh()
    window.start_new_expense("日常", [invoice, itinerary])

    title, day, amount = window.expense_inputs
    assert day.text() == "2026-10-21"
    assert "行程单乘车日" in project_field(window, QLabel, "发生日期来源").text()
    assert project_field(window, QComboBox, "支出类型").currentData() == "打车"
    preview = window.project_scroll.findChild(ProjectExportPreview)
    assert preview.summary.text().splitlines() == [
        "20261021-打车-02-发票及行程单-83.20.pdf",
        "导出勾选合并时 · 发票第 1 页 + 行程单第 2 页",
    ]
    window.detail_tabs.setCurrentWidget(window.attachment_scroll)
    window.project_file_jump.click()
    assert window.detail_tabs.currentWidget() is window.project_scroll
    preview.toggle.click()
    assert "20261021-打车-02-发票-83.20.pdf" in preview.details.text()
    assert "20261021-打车-02-行程单" in preview.details.text()

    title.setText("市内出行 1234567890")
    day.setText("20261022")
    amount.setText("85.40")
    amount.textEdited.emit("85.40")
    expected = "20261022-市内出行-发票及行程单-85.40.pdf"
    assert preview.summary.text().splitlines()[0] == expected

    confirm = next(button for button in window.findChildren(QPushButton) if button.text() == "确认并计入")
    confirm.click()
    snapshot = store.snapshot(batch.id)
    saved = snapshot.expenses[-1]
    assert (saved.date, saved.kind) == ("2026-10-22", "打车")
    plan = build_plan(snapshot, merge_taxi=True)
    assert [Path(output.relative_path).name for output in plan.files if output.expense_id == saved.id] == [expected]


def test_late_ocr_from_another_attachment_fills_blanks_and_preserves_manual_fields(workspace, tmp_path, monkeypatch):
    store, batch, window = workspace
    invoice = add_pdf(store, batch, tmp_path, "发票.pdf", 8320)
    itinerary = add_pdf(store, batch, tmp_path, "行程单.pdf", 8321)
    window.refresh()
    window.start_new_expense("日常", [invoice, itinerary])
    assert window.current_attachment.id == invoice.id
    _, day, _ = window.expense_inputs
    kind = project_field(window, QComboBox, "支出类型")
    source = project_field(window, QLabel, "发生日期来源")
    assert not day.text() and not kind.currentData()
    replies = []
    monkeypatch.setattr(window, "run_job", lambda action, success, failure, **kwargs: replies.append(success))

    window.queue_ocr(itinerary)
    replies.pop()({
        "kind": "行程单", "title": "打车", "expense_date": "2026-10-21",
        "evidence": {"expense_date": {"page": 1, "text": "乘车日期 2026-10-21"}},
    })
    assert (day.text(), kind.currentData()) == ("2026-10-21", "打车")
    assert "行程单乘车日" in source.text()

    day.setText("2026-10-23")
    day.entry.textEdited.emit(day.text())
    kind.setCurrentIndex(kind.findData("住宿"))
    kind.activated.emit(kind.currentIndex())
    window.queue_ocr(invoice)
    replies.pop()({"kind": "发票", "title": "打车", "expense_date": "2026-10-24", "total_cents": 8320})
    assert (day.text(), kind.currentData()) == ("2026-10-23", "住宿")
    assert "2 个候选日期，请核对" in source.text()
    assert "2026-10-21" in source.toolTip() and "2026-10-24" in source.toolTip()

    day.entry.clear()
    day.entry.textEdited.emit("")
    kind.setCurrentIndex(kind.findData(""))
    kind.activated.emit(kind.currentIndex())
    window.queue_ocr(invoice)
    replies.pop()({"kind": "发票", "title": "打车", "invoice_date": "2026-10-25", "total_cents": 8320})
    assert (day.text(), kind.currentData()) == ("", "")
    assert "附件建议 2026-10-21" in source.text()


def test_project_preview_labels_existing_combined_pdf(workspace, tmp_path):
    store, batch, window = workspace
    item = add_pdf(store, batch, tmp_path, "合并.pdf", 8320, recognition={
        "kind": "发票", "title": "打车", "expense_date": "2026-10-21", "total_cents": 8320,
        "document_kinds": ["发票", "行程单"],
    })
    window.refresh()
    window.start_new_expense("日常", [item])

    preview = window.project_scroll.findChild(ProjectExportPreview)
    assert "已有合并件" in preview.summary.text()
    assert "勾选合并" not in preview.summary.text()


def test_project_preview_uses_clean_hotel_title_and_infers_type(workspace, tmp_path):
    store, batch, window = workspace
    item = add_pdf(store, batch, tmp_path, "20260804-酒店住宿-1晚-546.92元.pdf", 54692, recognition={
        "kind": "发票", "invoice_date": "2026-08-05", "total_cents": 54692,
    })
    window.refresh()
    window.start_new_expense("日常", [item])

    assert window.expense_inputs[0].text() == "酒店住宿-1晚"
    assert project_field(window, QComboBox, "支出类型").currentData() == "住宿"
    preview = window.project_scroll.findChild(ProjectExportPreview)
    assert preview.summary.text() == "20260805-酒店住宿-1晚-发票-546.92.pdf"

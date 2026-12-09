from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QMimeData, QPoint, QUrl, Qt
from PySide6.QtGui import QDropEvent
from PySide6.QtWidgets import QComboBox, QFileDialog, QPushButton

from reimbursement import ui
from reimbursement.exporter import build_plan
from reimbursement.grouping_dialog import GroupingDialog
from reimbursement.models import money
from reimbursement.recognition import parse_pages
from reimbursement.smoke import write_pdf
from reimbursement.store import PendingExpenseDraft, Store


@pytest.fixture
def workspace(qt, tmp_path, monkeypatch):
    with closing(Store(tmp_path / "app")) as store:
        batch = store.create_batch("测试人", "测试组", "2026-11-10")
        window = ui.MainWindow(store, Path("unused"))
        try:
            window.reload_batches(batch.id)
            monkeypatch.setattr(window, "warn", lambda message: pytest.fail(str(message)))
            yield window, store, batch.id
        finally:
            window.close()


def put_pdf(root, name, marker):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    write_pdf(path, marker)
    return path


def add_recognized(store, batch_id, root, name, marker, recognition, category="差旅"):
    path = put_pdf(root, name, marker)
    attachment, _ = store.import_file(batch_id, category, path)
    return store.update_attachment(attachment.id, recognition=recognition)


def test_default_buttons_import_loose_even_with_a_selected_expense(workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    expense = store.create_expense(batch_id, "日常", title="已有项目", status="pending")
    source = put_pdf(tmp_path, "散件发票.pdf", 3000)
    attached = put_pdf(tmp_path, "明确补件.pdf", 4000)
    chosen = [source, attached]
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(chosen.pop(0))], ""))
    monkeypatch.setattr(window, "queue_ocr", lambda item: None)

    window.refresh(("expense", expense.id))
    window.import_buttons[1].click()
    assert store.snapshot(batch_id).attachments[0].expense_id is None

    window.refresh(("expense", expense.id))
    window.add_current_project_attachment.click()
    saved = {item.original_name: item.expense_id for item in store.snapshot(batch_id).attachments}
    assert saved == {source.name: None, attached.name: expense.id}


def test_folder_picker_recurses_classifies_and_reports_duplicates(workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    folder = tmp_path / "报销整包"
    expense = store.create_expense(batch_id, "其他", title="已有项目")
    train = put_pdf(folder, "差旅/票据/车票.PDF", 12000)
    shopping = put_pdf(folder, "日常/购物.pdf", 4250)
    unspecified = put_pdf(folder, "凭证.pdf", 3500)
    duplicate = folder / "差旅" / "同一张车票.pdf"
    duplicate.write_bytes(train.read_bytes())
    (folder / "汇总.xlsx").write_bytes(b"spreadsheet")
    put_pdf(folder, "__MACOSX/不采集.pdf", 2700)
    put_pdf(folder, ".隐藏/不采集.pdf", 3400)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(folder))
    monkeypatch.setattr(window, "queue_ocr", lambda item: None)

    window.refresh(("expense", expense.id))
    window.folder_import_buttons[2].click()
    saved = store.snapshot(batch_id).attachments
    assert {item.category for item in saved} == {"差旅", "日常", "其他"}
    assert {item.original_name for item in saved if item.category != "差旅"} == {shopping.name, unspecified.name}
    assert all(item.expense_id is None for item in saved)
    assert "已导入 3 份凭证，跳过 1 份重复文件 / 1 份非凭证文件" in window.import_summary.text()
    assert train.read_bytes() == duplicate.read_bytes()


def send_drop(lane, point, *paths):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    event = QDropEvent(point, Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, mime,
                       Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
    lane.dropEvent(event)
    assert event.isAccepted() and event.dropAction() == Qt.DropAction.CopyAction


def test_mixed_drop_on_blank_is_loose_and_only_expense_card_targets_project(qt, workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    expense = store.create_expense(batch_id, "日常", title="已有项目", status="pending")
    loose = put_pdf(tmp_path, "散件.pdf", 2320)
    folder = tmp_path / "一组附件"
    nested = put_pdf(folder, "其他/第二份.pdf", 2321)
    attached = put_pdf(tmp_path, "补件.pdf", 2322)
    result = put_pdf(tmp_path, "在附件行边上放下.pdf", 2323)
    monkeypatch.setattr(window, "queue_ocr", lambda item: None)
    window.show()
    window.refresh(("expense", expense.id))
    qt.processEvents()
    lane = window.lanes["日常"]

    blank = QPoint(8, lane.viewport().height() - 2)
    assert lane.itemAt(blank) is None
    send_drop(lane, blank, loose, folder)
    card = lane.topLevelItem(0)
    send_drop(lane, lane.visualItemRect(card).center(), attached)
    card = lane.topLevelItem(0)
    assert card.isExpanded()
    send_drop(lane, lane.visualItemRect(card.child(0)).center(), result)

    saved = {item.original_name: (item.category, item.expense_id) for item in store.snapshot(batch_id).attachments}
    assert saved == {
        loose.name: ("日常", None), nested.name: ("其他", None), attached.name: ("日常", expense.id),
        result.name: ("日常", None),
    }


def drive_grouping_dialog(monkeypatch, window, *, select_trip=None, remove_duplicates=False):
    seen = []

    def accept(dialog):
        seen.append(dialog.selected_suggestions())
        if select_trip is not None:
            combo = next(combo for combo in dialog.findChildren(QComboBox) if combo.findData(select_trip) >= 0)
            combo.setCurrentIndex(combo.findData(select_trip))
        if remove_duplicates:
            assert not dialog.remove_duplicates.isChecked()
            dialog.remove_duplicates.setChecked(True)
        generate = next(button for button in dialog.findChildren(QPushButton)
                        if button.text() in {"生成所选项目", "移除重复散页"})
        if generate.isEnabled():
            generate.click()
        else:
            dialog.reject()
        return dialog.result()

    monkeypatch.setattr(GroupingDialog, "exec", accept)
    monkeypatch.setattr(window, "run_job", lambda action, success, failure, **kwargs: success(action()))
    return seen


def test_grouping_creates_pending_rides_with_dates_and_one_trip_and_is_idempotent(workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    trip = store.create_trip(batch_id, "测试差旅", "2026-10-20", "2026-10-22")
    for index, (cents, day) in enumerate(((8320, "2026-10-20"), (3500, "2026-10-21"))):
        invoice = parse_pages([(1, f"电子发票\n滴滴出行\n开票日期2026-10-25\n价税合计 ¥{money(cents)}")])
        itinerary = parse_pages([(1, f"滴滴行程单\n乘车日{day}\n行程总金额 ¥{money(cents)}")])
        add_recognized(store, batch_id, tmp_path, f"{index}-发票.pdf", cents, invoice)
        add_recognized(store, batch_id, tmp_path, f"{index}-行程单.pdf", cents + 1, itinerary)
    trip_material = add_recognized(store, batch_id, tmp_path, "行程补充资料.pdf", 123,
                                   {"kind": "订单", "paid_cents": 123})
    store.update_attachment(trip_material.id, trip_id=trip.id)
    window.refresh()
    seen = drive_grouping_dialog(monkeypatch, window, select_trip=trip.id)
    assert window.smart_group_overview_button.isEnabled()
    window.smart_group_overview_button.click()
    assert len(seen) == 1 and len(seen[0]) == 2
    saved = store.snapshot(batch_id)
    assert [(item.date, item.amount_cents, item.kind, item.status, item.trip_id) for item in saved.expenses] == [
        ("2026-10-20", 8320, "打车", "pending", trip.id), ("2026-10-21", 3500, "打车", "pending", trip.id),
    ]
    assert window.selected == ("expense", saved.expenses[0].id)
    assert window.summary.text() == "¥0.00"
    assert not window.smart_group_overview_button.isEnabled()
    window.open_smart_grouping()
    assert store.snapshot(batch_id) == saved and len(seen) == 1


def test_grouping_keeps_suspected_duplicate_scans_unselected_on_repeated_runs(workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    common = {"title": "打车", "expense_date": "2026-10-21", "total_cents": 3500}
    combined = add_recognized(store, batch_id, tmp_path, "已有合并件.pdf", 3500, {
        **common, "kind": "发票", "document_kinds": ["发票", "行程单"],
    })
    add_recognized(store, batch_id, tmp_path, "发票散页.pdf", 3501, {**common, "kind": "发票"})
    add_recognized(store, batch_id, tmp_path, "行程单散页.pdf", 3502, {**common, "kind": "行程单"})
    window.refresh()
    seen = drive_grouping_dialog(monkeypatch, window)

    window.smart_group_button.click()
    assert [[item.id for item in row.attachments] for row in seen[0]] == [[combined.id]]
    saved = store.snapshot(batch_id)
    assert len(saved.expenses) == 1
    assert sum(item.expense_id is not None for item in saved.attachments) == 1
    window.smart_group_button.click()
    assert seen[1] == () and store.snapshot(batch_id) == saved


@pytest.mark.parametrize("remove_later", [False, True])
def test_grouping_can_clear_duplicate_export_blockers_and_preserve_originals(workspace, tmp_path, monkeypatch, remove_later):
    window, store, batch_id = workspace
    common = {"title": "打车", "expense_date": "2026-10-21", "total_cents": 3500}
    combined = add_recognized(store, batch_id, tmp_path, "已有合并件.pdf", 3500, {
        **common, "kind": "发票", "document_kinds": ["发票", "行程单"],
    }, "日常")
    invoice = add_recognized(store, batch_id, tmp_path, "发票散页.pdf", 3501, {**common, "kind": "发票"}, "日常")
    itinerary = add_recognized(store, batch_id, tmp_path, "行程单散页.pdf", 3502, {**common, "kind": "行程单"}, "日常")
    originals = {tmp_path / item.original_name: (tmp_path / item.original_name).read_bytes()
                 for item in (combined, invoice, itinerary)}
    other_batch = store.create_batch("其他批次", "测试组", "2026-11-08")
    shared, _ = store.import_file(other_batch.id, "日常", tmp_path / invoice.original_name)
    window.refresh()
    drive_grouping_dialog(monkeypatch, window, remove_duplicates=not remove_later)
    window.open_smart_grouping()

    if remove_later:
        assert len(store.snapshot(batch_id).attachments) == 3
        drive_grouping_dialog(monkeypatch, window, remove_duplicates=True)
        window.open_smart_grouping()

    snapshot = store.snapshot(batch_id)
    (saved,) = snapshot.expenses
    assert [item.id for item in snapshot.attachments] == [combined.id]
    assert snapshot.attachments[0].expense_id == saved.id
    assert "移除 2 份疑似重复散页" in window.statusBar().currentMessage()
    assert all(path.read_bytes() == content for path, content in originals.items())
    assert shared.path == invoice.path and shared.path.is_file()
    assert not itinerary.path.exists()
    assert store.snapshot(other_batch.id).attachments == (shared,)

    store.save_expense_with_vouchers(saved.id, {}, pending_ocr_ids=(), status="included")
    plan = build_plan(store.snapshot(batch_id), merge_taxi=True)
    assert not plan.errors and plan.total_cents == 3500
    assert len(plan.files) == 1 and plan.files[0].attachments == snapshot.attachments


def test_waiting_for_grouping_resumes_after_ocr(qt, workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    source = put_pdf(tmp_path, "待识别.pdf", 7890)
    item, _ = store.import_file(batch_id, "日常", source)
    window.refresh()
    seen = drive_grouping_dialog(monkeypatch, window)
    synchronous = window.run_job
    jobs = []
    monkeypatch.setattr(window, "run_job", lambda action, success, failure, **kwargs: jobs.append(success))
    requests = []
    monkeypatch.setattr(window, "ask_grouping_ocr", lambda count: requests.append(count) or "wait")
    window.queue_ocr(item)
    window.smart_group_button.click()
    assert requests == [1] and not seen
    monkeypatch.setattr(window, "run_job", synchronous)
    jobs.pop()({"kind": "订单", "title": "采购", "paid_cents": 7890, "expense_date": "2026-10-21"})
    qt.processEvents()

    assert len(seen) == 1
    (saved,) = store.snapshot(batch_id).expenses
    assert (saved.title, saved.amount_cents, saved.status) == ("采购", 7890, "pending")


def test_grouping_can_use_current_results_while_another_attachment_is_in_ocr(workspace, tmp_path, monkeypatch):
    window, store, batch_id = workspace
    recognized = add_recognized(store, batch_id, tmp_path, "已识别.pdf", 1200,
                                {"kind": "订单", "paid_cents": 1200}, "日常")
    unresolved, _ = store.import_file(batch_id, "日常", put_pdf(tmp_path, "待识别.pdf", 1800))
    window.refresh()
    window.ocr_jobs[unresolved.id] = object()
    seen = drive_grouping_dialog(monkeypatch, window)
    choices = []
    monkeypatch.setattr(window, "ask_grouping_ocr", lambda count: choices.append(count) or "now")

    window.smart_group_button.click()

    assert choices == [1]
    assert [[item.id for item in row.attachments] for row in seen[0]] == [[recognized.id]]
    assert store.snapshot(batch_id).attachments[1].expense_id is None


def test_store_rolls_back_grouping_batch_when_material_has_since_joined_trip(workspace, tmp_path):
    _, store, batch_id = workspace
    trip = store.create_trip(batch_id, "测试差旅", "2026-10-20", "2026-10-22")
    ready, _ = store.import_file(batch_id, "差旅", put_pdf(tmp_path, "仍可归组.pdf", 1800))
    moved, _ = store.import_file(batch_id, "差旅", put_pdf(tmp_path, "现为行程材料.pdf", 1801))
    store.update_attachment(moved.id, trip_id=trip.id)
    drafts = [PendingExpenseDraft(
        category="差旅", title="合成打车", date="2026-10-21", kind="打车", trip_id=trip.id,
        attachments=(replace(item, kind="发票", amount_cents=1800),),
    ) for item in (ready, moved)]
    before = store.snapshot(batch_id)

    with pytest.raises(ValueError, match="已关联行程"):
        store.create_pending_expenses(batch_id, drafts)

    assert store.snapshot(batch_id) == before


def test_store_rejects_grouping_if_attachment_id_now_refers_to_different_content(workspace, tmp_path):
    _, store, batch_id = workspace
    replacement, _ = store.import_file(batch_id, "日常", put_pdf(tmp_path, "新附件.pdf", 2400))
    stale = replace(replacement, sha256="different digest", kind="发票", amount_cents=1800)
    draft = PendingExpenseDraft(category="日常", title="旧建议", date="", kind="", attachments=(stale,))

    with pytest.raises(ValueError, match="附件已变更"):
        store.create_pending_expenses(batch_id, [draft])

    snapshot = store.snapshot(batch_id)
    assert not snapshot.expenses and snapshot.attachments == (replacement,)


def test_store_rolls_back_generated_projects_and_preserves_blobs_if_cleanup_targets_selected_material(workspace, tmp_path):
    _, store, batch_id = workspace
    selected, _ = store.import_file(batch_id, "日常", put_pdf(tmp_path, "要生成的发票.pdf", 1800))
    loose, _ = store.import_file(batch_id, "日常", put_pdf(tmp_path, "未选散页.pdf", 1801))
    draft = PendingExpenseDraft(category="日常", title="合成项目", date="2026-10-21", kind="打车",
                                attachments=(replace(selected, kind="发票", amount_cents=1800),))
    before = store.snapshot(batch_id)

    with pytest.raises(ValueError, match="待移除的重复散页已变更或已归属"):
        store.create_pending_expenses(batch_id, [draft], discard_duplicates=[loose, selected])

    assert store.snapshot(batch_id) == before
    assert selected.path.is_file() and loose.path.is_file()

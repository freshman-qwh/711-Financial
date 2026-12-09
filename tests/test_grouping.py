from dataclasses import replace
from pathlib import Path

import pytest

from reimbursement.grouping import suggest_groups
from reimbursement.models import Attachment


def attachment(item_id, kind, *, category="日常", suffix=".pdf", **ocr):
    name = f"材料 {item_id}{suffix}"
    return Attachment(item_id, 1, category, None, name, str(item_id), Path(name), "", None, "", {"kind": kind, **ocr})


def invoice(item_id, cents, day="", **fields):
    return attachment(item_id, "发票", total_cents=cents, invoice_date=day, **fields)


def ride(item_id, cents, day="", **fields):
    return attachment(item_id, "行程单", total_cents=cents, expense_date=day, title="打车", **fields,
                      evidence={"expense_date": {"text": f"乘车日期 {day}"}})


def ids(suggestion):
    return tuple(item.id for item in suggestion.attachments)


def test_groups_different_taxi_amounts_and_prefills_ride_dates_and_type():
    first = invoice(1, 8320, "2026-08-08")
    second = invoice(2, 3500, "2026-08-09")
    first_ride = ride(4, 8320, "2026-08-04")
    second_ride = ride(3, 3500, "2026-08-05")

    result = suggest_groups([second_ride, first_ride, first, second])

    assert result.scanned_count == 4
    assert not result.ungrouped
    assert [ids(group) for group in result.suggestions] == [(1, 4), (2, 3)]
    assert [(group.amount_cents, group.date) for group in result.suggestions] == [(8320, "2026-08-04"), (3500, "2026-08-05")]
    assert all(group.kind == group.title == "打车" and "乘车日" in group.date_source and group.default_selected
               for group in result.suggestions)
    assert result.suggestions[0].reason == "同金额 ¥83.20，发票与行程单配对"


@pytest.mark.parametrize("itinerary_days", [("", ""), ("2026-08-04", "2026-08-04")])
def test_colliding_amounts_are_flagged_without_arbitrary_pairs(itinerary_days):
    vouchers = [invoice(1, 3500, "2026-08-04"), invoice(2, 3500, "2026-08-04"),
                ride(3, 3500, itinerary_days[0]), ride(4, 3500, itinerary_days[1])]

    result = suggest_groups(vouchers)

    assert [ids(group) for group in result.suggestions] == [(1,), (2,)]
    assert all(not group.default_selected and "同金额 ¥35.00 有多笔候选" in group.warnings[0]
               for group in result.suggestions)
    assert [item.id for item in result.ungrouped] == [3, 4]
    assert set(result.ungrouped_warnings) == {3, 4}


def test_unique_same_date_pairs_disambiguate_equal_amounts():
    vouchers = [invoice(1, 3500, "2026-08-05"), invoice(2, 3500, "2026-08-04"),
                ride(3, 3500, "2026-08-04"), ride(4, 3500, "2026-08-05")]

    result = suggest_groups(vouchers)

    assert [ids(group) for group in result.suggestions] == [(1, 4), (2, 3)]
    assert all(group.default_selected and "同日期" in group.reason for group in result.suggestions)


def test_amount_collision_with_only_one_exact_date_does_not_guess_the_other_pair():
    vouchers = [invoice(1, 3500, "2026-08-05"), invoice(2, 3500, "2026-08-04"),
                ride(3, 3500, "2026-08-04"), ride(4, 3500, "2026-08-06")]

    result = suggest_groups(vouchers)

    assert [ids(group) for group in result.suggestions] == [(1,), (2, 3)]
    assert not result.suggestions[0].default_selected
    assert result.suggestions[1].default_selected
    assert [item.id for item in result.ungrouped] == [4]


def test_strong_invoice_and_order_anchors_transitively_precede_amount_pairs():
    ticket = invoice(1, 5000, invoice_number="  ００１２３ ", order_number=" X-35 ")
    payment = attachment(2, "支付记录", paid_cents=3100, order_number="x-35")
    verification = attachment(3, "发票核验", invoice_number="00 123")
    coincidental = ride(4, 5000)

    result = suggest_groups([ticket, payment, verification, coincidental])

    (group,) = result.suggestions
    assert ids(group) == (1, 2, 3)
    assert "发票号码" in group.reason and "订单号" in group.reason
    assert group.amount_cents == 5000 and group.default_selected
    assert group.attachments[0].invoice_number == "00123"
    assert [item.id for item in result.ungrouped] == [4]
    assert not ticket.invoice_number


def test_shared_invoice_number_with_conflicting_amounts_keeps_group_unchecked():
    result = suggest_groups([invoice(1, 8000, invoice_number="01234"), invoice(2, 8100, invoice_number="01234")])

    (group,) = result.suggestions
    assert ids(group) == (1, 2)
    assert group.amount_cents is None and not group.default_selected
    assert "同一发票号码识别到不同金额" in group.warnings[0]


def test_strong_anchor_with_just_auxiliary_files_does_not_create_a_project():
    result = suggest_groups([attachment(1, "支付记录", order_number="O18686"),
                             attachment(2, "运单明细", order_number="O18686")])

    assert not result.suggestions
    assert [item.id for item in result.ungrouped] == [1, 2]


@pytest.mark.parametrize("use_native_ids", [True, False])
def test_combined_pdf_beats_split_pages_even_with_a_shared_invoice_number(use_native_ids):
    kinds = [] if use_native_ids else ["发票", "行程单", "支付记录"]
    combined = invoice(1, 8320, invoice_number="003456", document_kinds=kinds, title="打车")
    split_invoice = invoice(2, 8320, invoice_number="003456")
    split_itinerary = ride(3, 8320, "2026-08-04")

    result = suggest_groups([combined, split_invoice, split_itinerary], combined_pdf_ids=[1] if use_native_ids else [])

    kept, review = result.suggestions
    assert ids(kept) == (1,) and kept.reason == "已有合并件" and kept.default_selected
    assert ids(review) == (2, 3) and not review.default_selected
    assert "疑似与已有合并件重复" in review.warnings[0]


def test_combined_amount_still_warns_after_creating_project_and_across_categories():
    combined = replace(invoice(1, 8320, document_kinds=["发票", "行程单"]), expense_id=123)
    split_invoice = invoice(2, 8320, category="差旅")
    split_itinerary = ride(3, 8320, "2026-08-04")

    result = suggest_groups([combined, split_invoice, split_itinerary])

    assert result.scanned_count == 2
    (review,) = result.suggestions
    assert ids(review) == (2,) and not review.default_selected
    assert review.category == "差旅"
    assert "疑似与已有合并件重复" in result.ungrouped_warnings[3]


def test_idempotency_only_loose_attachments_are_scanned():
    vouchers = [invoice(1, 12500), ride(2, 12500), replace(invoice(3, 10000), trip_id=51)]
    first = suggest_groups(vouchers)
    created_ids = {item.id for group in first.suggestions for item in group.attachments}

    second = suggest_groups(replace(item, expense_id=12) if item.id in created_ids else item for item in vouchers)

    assert created_ids == {1, 2}
    assert second.scanned_count == 0 and not second.suggestions and not second.ungrouped


def test_independent_orders_and_tickets_and_unmatched_auxiliary_materials():
    vouchers = [attachment(1, "订单", paid_cents=2400, title="采购"), attachment(2, "车票", total_cents=9700),
                attachment(3, "支付记录", charged_cents=3200), attachment(4, "发票核验"),
                attachment(5, "水单", total_cents=7420), attachment(6, "运单明细"), attachment(7, "说明")]

    result = suggest_groups(vouchers)

    assert [ids(group) for group in result.suggestions] == [(1,), (2,)]
    assert [group.kind for group in result.suggestions] == ["采购", "交通"]
    assert [group.amount_cents for group in result.suggestions] == [2400, 9700]
    assert [item.id for item in result.ungrouped] == [3, 4, 5, 6, 7]


def test_saved_metadata_precedes_ocr_and_payment_charge_is_fallback_for_pairing():
    ticket = replace(attachment(1, "订单", paid_cents=7100), kind="车票", amount_cents=7000)
    payment = attachment(2, "支付记录", charged_cents=7000)

    result = suggest_groups([ticket, payment])

    (group,) = result.suggestions
    assert ids(group) == (1, 2)
    assert group.amount_cents == 7000 and group.kind == "交通"
    assert group.attachments[0].kind == "车票"


@pytest.mark.parametrize("ocr_title", ["", "住宿"])
def test_filename_fallback_supplies_lodging_title_and_type(ocr_title):
    source = replace(invoice(1, 54692, "2026-08-04", title=ocr_title),
                     original_name="20260804-酒店住宿-1晚-546.92元.pdf")

    (group,) = suggest_groups([source]).suggestions

    assert group.title == "酒店住宿-1晚"
    assert group.kind == "住宿"
    assert group.amount_cents == 54692


def test_numeric_travel_filename_does_not_hide_attachment_type():
    ticket = replace(attachment(1, "车票", total_cents=2000), original_name="302001234.pdf")

    (group,) = suggest_groups([ticket]).suggestions

    assert group.title == group.kind == "交通"

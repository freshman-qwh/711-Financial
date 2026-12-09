from dataclasses import replace
from pathlib import Path

import pytest

from reimbursement.field_suggestions import suggest_expense_fields, suggest_expense_title, title_from_filename
from reimbursement.models import Attachment
from reimbursement.recognition import parse_pages


def _attachment(text, *, kind="", id=1):
    recognition = parse_pages([(1, text)]) if text else None
    return Attachment(
        id=id, batch_id=1, category="差旅", expense_id=None, original_name=f"材料-{id}.pdf", sha256="",
        path=Path(f"材料-{id}.pdf"), kind=kind, amount_cents=None, invoice_number="", recognition=recognition,
    )


def test_ride_date_from_itinerary_beats_invoice_and_payment_dates():
    invoice = _attachment("电子发票\n开票日期：2026-10-25", id=1)
    itinerary = _attachment("滴滴网约车行程单\n乘车日期：2026-10-21", id=2)
    payment = _attachment("支付记录\n支付时间：2026-10-22", id=3)

    suggested = suggest_expense_fields([invoice, payment, itinerary])
    assert suggested == suggest_expense_fields([itinerary, invoice, payment])
    assert suggested.kind == "打车"
    assert suggested.date == "2026-10-21"
    assert suggested.date_source == "来自行程单乘车日"
    assert suggested.conflicting_dates == ()


@pytest.mark.parametrize("text, kind, source", [
    ("铁路车票\n发车日：2026-10-21", "交通", "来自车票发车日"),
    ("酒店水单\n入住日：2026-10-21", "住宿", "来自水单入住日"),
    ("订单详情\n商品总价：¥450\n成交日期：2026-10-21", "采购", "来自订单成交日"),
    ("支付记录\n交易日期：2026-10-21", "", "来自支付记录交易日"),
])
def test_other_business_dates_take_precedence(text, kind, source):
    invoice = _attachment("电子发票\n开票日期：2026-10-25", id=1)
    related = _attachment(text, id=2)
    suggested = suggest_expense_fields([invoice, related])

    assert suggested.date == "2026-10-21"
    assert suggested.date_source == source
    assert suggested.kind == kind


def test_invoice_date_precedes_payment_date_as_fallback():
    invoice = _attachment("电子发票\n开票日期：2026-10-25", id=1)
    payment = _attachment("交易详情\n付款时间：2026-10-22", id=2)

    suggested = suggest_expense_fields([payment, invoice])
    assert suggested.date == "2026-10-25"
    assert suggested.date_source == "来自发票开票日"
    assert suggested.conflicting_dates == ()

    suggested = suggest_expense_fields([payment])
    assert suggested.date == "2026-10-22"
    assert suggested.date_source == "来自附件支付日期"


def test_competing_business_dates_are_reported_without_using_invoice_as_tiebreaker():
    invoice = _attachment("电子发票\n开票日期：2026-10-25", id=1)
    itinerary = _attachment("网约车行程单\n乘车日期：2026-10-21", id=2)
    duplicate = _attachment("打车行程单\n行程日期：2026-10-21", id=3)
    order = _attachment("订单详情\n成交时间：2026-10-23", id=4)

    suggested = suggest_expense_fields([duplicate, invoice, itinerary])
    assert suggested.date == "2026-10-21"
    assert suggested.date_source == "来自行程单乘车日"
    assert suggested.conflicting_dates == ()

    suggested = suggest_expense_fields([duplicate, invoice, order, itinerary])
    assert suggested.date == ""
    assert suggested.conflicting_dates == ("2026-10-21", "2026-10-23")
    assert suggested.kind == "打车"


def test_contested_dates_in_one_attachment_are_also_reported():
    itinerary = _attachment("网约车行程单\n乘车日期：2026-10-21\n乘车日期：2026-10-22")
    invoice = _attachment("电子发票\n开票日期：2026-10-25", id=2)

    suggested = suggest_expense_fields([itinerary, invoice])
    assert suggested.date == ""
    assert suggested.conflicting_dates == ("2026-10-21", "2026-10-22")


@pytest.mark.parametrize("text, attachment_type, expected", [
    ("电子发票\n产品：高德打车服务", "", "打车"),
    ("酒店水单", "", "住宿"),
    ("", "水单", "住宿"),
    ("订单详情\n已出票\n航班号：AA1234", "", "交通"),
    ("电子发票\n高速通行费", "", "交通"),
    ("订单信息共七项\n商品总价：¥470\n运费：¥0\n实付款：¥450", "", "采购"),
    ("订单详情", "", ""),
    ("行程单", "", ""),
    ("滴滴货运行程单", "", ""),
])
def test_infers_expense_type_from_attachment_evidence(text, attachment_type, expected):
    suggested = suggest_expense_fields([_attachment(text, kind=attachment_type)])
    assert suggested.kind == expected


def test_distinct_expense_types_need_a_manual_choice():
    hotel = _attachment("住宿水单", id=1)
    train = _attachment("铁路电子客票", id=2)

    assert suggest_expense_fields([hotel, train]).kind == ""


@pytest.mark.parametrize("filename, expected", [
    ("20260804-酒店住宿-1晚-546.92元.pdf", "酒店住宿-1晚"),
    ("2026-08-04_酒店住宿-1晚-546.92-发票-电子发票.pdf", "酒店住宿-1晚"),
    ("2026-08-04_酒店住宿-1晚-电子发票-¥546.92.PDF", "酒店住宿-1晚"),
    ("20260230-酒店住宿-546.92.pdf", "20260230-酒店住宿"),
    ("20260804会议材料-00245.pdf", "20260804会议材料-00245"),
    ("讨论会-2次-样品-1.2版.png", "讨论会-2次-样品-1.2版"),
    ("20260804-电子发票-546.92.pdf", ""),
])
def test_filename_title_strips_only_date_and_trailing_voucher_fragments(filename, expected):
    assert title_from_filename(filename) == expected


@pytest.mark.parametrize("name", ["桂花酒店", "金桂宾馆", "校外住宿", "柳巷民宿", "榕树客栈"])
def test_lodging_inferred_from_project_title_or_attachment_text(name):
    assert suggest_expense_fields([], title=name).kind == "住宿"
    invoice = _attachment(f"电子发票\n{name}\n价税合计：¥546.92")
    assert suggest_expense_fields([invoice]).kind == "住宿"


def test_specific_filename_title_is_preferred_to_generic_lodging_ocr():
    invoice = replace(_attachment("电子发票\n住宿服务", kind="发票"),
                      original_name="20260804-酒店住宿-1晚-546.92元.pdf")
    payment = replace(_attachment("支付记录", id=2), original_name="付款截图.png")

    assert suggest_expense_title([invoice, payment]) == "酒店住宿-1晚"
    assert suggest_expense_fields([invoice, payment]).kind == "住宿"


def test_distinct_primary_filenames_do_not_supply_an_arbitrary_title():
    first = replace(_attachment("电子发票"), original_name="第一项会议.pdf")
    second = replace(_attachment("电子发票", id=2), original_name="第二项会议.pdf")

    assert suggest_expense_title([first, second]) == ""


@pytest.mark.parametrize("filename", ["2387612258909556.pdf", "download_1234.pdf", "会议餐费.pdf"])
def test_unrelated_filename_does_not_override_recognized_expense_title(filename):
    invoice = replace(_attachment("电子发票", kind="发票"), original_name=filename)
    itinerary = replace(_attachment("网约车行程单", id=2), original_name="872615083498250.pdf")

    assert suggest_expense_title([invoice, itinerary]) == "打车"


def test_taxi_to_hotel_remains_a_taxi_expense():
    assert suggest_expense_fields([], title="打车去酒店").kind == "打车"

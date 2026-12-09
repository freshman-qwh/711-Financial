import json
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from reimbursement import recognition
from reimbursement.models import voucher_total_cents
from reimbursement.recognition import parse_pages, recognize, render_preview


def _pdf(
    path,
    *,
    text: bytes = b"",
    layout: bytes = b"",
    unicode_map: bytes = b"",
    page_count: int = 1,
) -> None:
    writer = PdfWriter()
    for _ in range(page_count):
        page = writer.add_blank_page(300, 200)
        if text or layout:
            font = DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
            if unicode_map:
                cmap = DecodedStreamObject()
                cmap.set_data(unicode_map)
                font[NameObject("/ToUnicode")] = writer._add_object(cmap)
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
            stream = DecodedStreamObject()
            stream.set_data(layout or b"BT /F1 14 Tf 10 130 Td (" + text + b") Tj ET")
            page.replace_contents(stream)
    writer.write(path)


def _invoice_pdf(path, number: str = "", amount: str = "12.34") -> None:
    # Map visible placeholder glyphs to Chinese so this test needs no CJK font.
    pairs = zip("ABCDEFGHIJKLM", "发票号码开日期电子价税合计", strict=True)
    chars = "\n".join(f"<{ord(glyph):02X}> <{ord(character):04X}>" for glyph, character in pairs)
    cmap = (
        "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        "/CMapName /InvoiceLabels def\n/CMapType 2 def\n"
        "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        f"13 beginbfchar\n{chars}\nendbfchar\n"
        "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
    )
    layout = (
        "BT /F1 9 Tf\n"
        "1 0 0 1 25 180 Tm (HIAB) Tj\n"
        "1 0 0 1 105 160 Tm (ABCD:) Tj\n"
        "1 0 0 1 105 145 Tm (EBFG:) Tj\n"
        f"1 0 0 1 30 70 Tm (JKLM: {amount}) Tj\n"
        "1 0 0 1 150 145 Tm (2026-08-21) Tj\n"
        f"1 0 0 1 150 160 Tm ({number}) Tj\nET"
    )
    _pdf(path, layout=layout.encode("ascii"), unicode_map=cmap.encode("ascii"))


def test_invoice_keeps_net_tax_gross_and_invoice_date_separate() -> None:
    result = parse_pages(
        [
            (
                2,
                "电子发票（普通发票）\n发 票 号 码：12345678901234567890\n开票日期：2026 年 09 月 19 日\n"
                "合 计\n￥2442.48 ￥317.52\n价税合计（大写）贰仟柒佰陆拾圆整（小写）￥2,760.00",
            )
        ]
    )
    assert result["kind"] == "发票"
    assert result["invoice_number"] == "12345678901234567890"
    assert result["invoice_date"] == "2026-09-19"
    assert result["expense_date"] == ""
    assert result["subtotal_cents"] == 244248
    assert result["tax_cents"] == 31752
    assert result["total_cents"] == 276000
    assert result["paid_cents"] is None
    assert result["evidence"]["total_cents"]["page"] == 2
    assert "2,760.00" in result["evidence"]["total_cents"]["text"]
    assert json.loads(json.dumps(result, ensure_ascii=False)) == result


def test_itinerary_dates_and_totals_are_independent_of_opening_date() -> None:
    result = parse_pages(
        [
            (
                1,
                "滴滴网约车行程单\n申请日期：2026-10-25\n行程起止日期：2026-10-21至2026-10-21\n"
                "开票日期：2026-10-25\n费用合计：¥225.60",
            )
        ]
    )
    assert result["kind"] == "行程单"
    assert result["title"] == "打车"
    assert result["expense_date"] == "2026-10-21"
    assert result["invoice_date"] == "2026-10-25"
    assert result["total_cents"] == 22560


def test_out_of_order_invoice_summary_requires_three_reconciling_currency_values() -> None:
    template = (
        "电子发票 增值税专用发票\n价税合计 大写 小写\n"
        "其他列标题\n￥2442.48 ￥317.52\n￥{}\n分项 1592.92 849.56"
    )
    result = parse_pages([(1, template.format("2760.00"))])
    assert (result["subtotal_cents"], result["tax_cents"], result["total_cents"]) == (244248, 31752, 276000)
    assert result["evidence"]["total_cents"]["page"] == 1

    result = parse_pages([(1, template.format("2760.01"))])
    assert result["subtotal_cents"] is result["tax_cents"] is result["total_cents"] is None


def test_payment_does_not_become_an_invoice_gross_or_expense_date() -> None:
    result = parse_pages(
        [(1, "交易详情\n支付时间：20260712\n支付金额：¥1535.00\n订单编号：123ABC987654321")]
    )
    assert result["kind"] == "支付记录"
    assert result["paid_cents"] == 153500
    assert result["total_cents"] is None
    assert result["payment_date"] == "2026-07-12"
    assert result["expense_date"] == ""
    assert result["order_number"] == "123ABC987654321"


@pytest.mark.parametrize("label", ["乘车日", "发车日", "入住日", "成交日期", "订单日期", "下单日期", "发车日期"])
def test_recognition_reads_explicit_business_date_labels(label):
    result = parse_pages([(1, f"{label}：2026-10-21\n开票日期：2026-10-25")])
    assert result["expense_date"] == "2026-10-21"
    assert label in result["evidence"]["expense_date"]["text"]
    assert result["invoice_date"] == "2026-10-25"


def test_conflicting_business_dates_preserve_candidates_for_project_review():
    result = parse_pages([(1, "行程单\n乘车日：2026-10-21\n乘车日：2026-10-20")])
    assert result["expense_date"] == ""
    assert result["expense_date_candidates"] == ["2026-10-20", "2026-10-21"]
    assert result["warnings"] == ["费用日期识别到多个不同值，请核对。"]


@pytest.mark.parametrize("passage, expected, evidence", [
    ("通行日期起：2026-08-04\n通行日期止：2026-08-05", "2026-08-04", "通行日期起"),
    ("通行日期起 通行日期止\n2026-08-04 2026-08-05", "2026-08-04", "通行日期起"),
    ("出口时间：2026-08-05 00:28\n入口时间：2026-08-04 23:56", "2026-08-04", "入口时间"),
    ("2026-08-04 23:56 入口\n2026-08-05 00:28 出口", "2026-08-04", "入口"),
    ("2026-08-04 23:56 入口：北京收费站\n2026-08-05 00:28 出口：廊坊收费站", "2026-08-04", "入口"),
    ("入口：2026-08-04 23:56\n出口：2026-08-05 00:28", "2026-08-04", "入口"),
    ("通行：2026-08-04 23:56", "2026-08-04", "通行"),
    ("出口：2026-08-05 00:28", "2026-08-05", "出口"),
])
def test_toll_invoice_uses_passage_date_evidence(passage, expected, evidence):
    result = parse_pages([(1, f"收费公路通行费电子发票\n开票日期：2026-08-12\n{passage}")])
    assert result["expense_date"] == expected
    assert result["invoice_date"] == "2026-08-12"
    assert evidence in result["evidence"]["expense_date"]["text"]
    assert "expense_date_candidates" not in result


def test_toll_overnight_passage_does_not_conflict_across_pages():
    result = parse_pages([
        (1, "收费公路通行费电子发票\n出口时间：2026-08-05 00:28"),
        (2, "收费公路通行费\n入口时间：2026-08-04 23:56"),
    ])
    assert result["expense_date"] == "2026-08-04"
    assert "expense_date_candidates" not in result


@pytest.mark.parametrize("receipt", [
    "电子发票\n开票日期：2026-08-12\n入口时间：2026-08-04 23:56",
    "收费公路通行费电子发票\n开票日期：2026-08-12\n入口：2026-08-04",
    "收费公路通行费电子发票\n开票日期：2026-08-12\n入口：东站",
])
def test_toll_date_fallback_does_not_reuse_unrelated_dates(receipt):
    result = parse_pages([(1, receipt)])
    assert result["expense_date"] == ""
    assert result["invoice_date"] == "2026-08-12"


@pytest.mark.parametrize("flight, evidence", [
    ("乘机日期：2026-08-04", "乘机日期"),
    ("航班日期：2026年8月4日", "航班日期"),
    ("日期\n2026-08-04", "日期"),
    ("CAN PEK CZ3100 2026-08-04 08:45", "航班行"),
    ("2026年8月4日 上海 北京 CA1832 08:45", "航班行"),
])
def test_aviation_itinerary_separates_flight_and_issue_dates(flight, evidence):
    result = parse_pages([(1, f"航空运输电子客票行程单\n填开日期：2026年8月12日\n{flight}")])
    assert result["expense_date"] == "2026-08-04"
    assert result["invoice_date"] == "2026-08-12"
    assert evidence in result["evidence"]["expense_date"]["text"]


def test_multiple_aviation_segments_keep_distinct_flight_dates_for_review():
    result = parse_pages([(1, "航空运输电子客票行程单\nCZ3100 2026-08-04\nCZ3101 2026年8月6日")])
    assert result["expense_date"] == ""
    assert result["expense_date_candidates"] == ["2026-08-04", "2026-08-06"]


@pytest.mark.parametrize("receipt", [
    "电子发票\n日期：2026-08-04\nCA1832 2026-08-04",
    "航空运输电子客票行程单\n航班号：CA1832 开票日期：2026-08-12",
    "航空运输电子客票行程单\n填开\n日期：2026-08-12",
    "航空运输电子客票行程单\n证件号：ET1234 2026-08-12",
])
def test_aviation_fallback_requires_flight_context_and_excludes_issue_metadata(receipt):
    assert parse_pages([(1, receipt)])["expense_date"] == ""


def test_conflicting_totals_remain_for_review_and_tax_rate_is_not_tax() -> None:
    result = parse_pages(
        [
            (1, "电子发票\n税额：13 %\n价税合计：¥222.50\n开票日期：2026-02-31"),
            (2, "电子发票\n价税合计：¥333.60"),
        ]
    )
    assert result["total_cents"] is None
    assert result["tax_cents"] is None
    assert result["invoice_date"] == ""
    assert any("多个" in warning for warning in result["warnings"])


@pytest.mark.parametrize("amount_line, expected", [
    ("￥864>", 86400),
    ("1288.80＞  ", 128880),
    ("864>123456789", None),
])
def test_issued_flight_order_amount_can_end_in_details_chevron(amount_line, expected):
    result = parse_pages([(1, f"订单详情\n已出票\n{amount_line}\n订单号：123456789")])
    assert result["kind"] == "订单"
    assert result["total_cents"] == expected


def test_preview_pdf_reports_count_and_rejects_invalid_page(tmp_path) -> None:
    path = tmp_path / "两页凭证.pdf"
    _pdf(path, page_count=2)
    preview, count = render_preview(path, 1)
    assert count == 2
    with Image.open(BytesIO(preview)) as image:
        assert image.format == "PNG"
        assert image.width <= recognition.PREVIEW_MAX_SIDE
    with pytest.raises(IndexError, match="超出范围"):
        render_preview(path, 2)


def test_preview_renders_extra_detail_at_a_bounded_resolution(tmp_path) -> None:
    path = tmp_path / "zoom.pdf"
    _pdf(path)
    default, _ = render_preview(path)
    enlarged, _ = render_preview(path, max_side=9000)
    with Image.open(BytesIO(default)) as low, Image.open(BytesIO(enlarged)) as high:
        assert low.width < high.width == recognition.PREVIEW_MAX_ZOOM_SIDE


def test_preview_respects_jpeg_exif_rotation(tmp_path) -> None:
    path = tmp_path / "订单截图.JPG"
    exif = Image.Exif()
    exif[274] = 6
    with Image.new("RGB", (30, 15), "white") as image:
        image.save(path, exif=exif)
    preview, count = render_preview(path)
    assert count == 1
    with Image.open(BytesIO(preview)) as image:
        assert image.size == (15, 30)
    with pytest.raises(IndexError, match="只有一页"):
        render_preview(path, 1)


def test_pdf_text_layer_precedes_ocr_and_input_bytes_stay_unchanged(tmp_path, monkeypatch) -> None:
    path = tmp_path / "text.pdf"
    _pdf(path, text=b"Payment confirmation receipt number 12345678")
    original = path.read_bytes()

    def unexpected_ocr(*args) -> str:
        pytest.fail("文字层存在，不应调用 OCR")

    monkeypatch.setattr(recognition, "_ocr_text", unexpected_ocr)
    result = recognize(path)
    assert "未识别出可用字段" in result["warnings"][0]
    assert path.read_bytes() == original


def test_pdf_metadata_coordinates_pair_labels_with_values_out_of_reading_order(tmp_path, monkeypatch) -> None:
    path = tmp_path / "分离标签.pdf"
    number = "12345678901234567890"
    _invoice_pdf(path, number)

    def unexpected_ocr(*args) -> str:
        pytest.fail("坐标已经找到发票号码和日期，不应调用 OCR")

    monkeypatch.setattr(recognition, "_ocr_text", unexpected_ocr)
    result = recognize(path)
    assert result["invoice_number"] == number
    assert result["invoice_date"] == "2026-08-21"
    assert result["total_cents"] == 1234
    assert result["evidence"]["invoice_number"]["source"] == "PDF 文字层"


def test_partial_pdf_ocr_only_fills_missing_fields_from_header_crop(tmp_path, monkeypatch) -> None:
    path = tmp_path / "发票号码缺少文字层.pdf"
    _invoice_pdf(path)
    number = "12345678901234567890"

    def fake_ocr(image, model_dir) -> str:
        assert image.mode == "RGB"
        assert image.height < 200 * 3.5 / 2
        assert model_dir == tmp_path
        return f"发票号码：{number}\n开票日期：2026-01-01\n价税合计：999.99"

    monkeypatch.setattr(recognition, "_ocr_text", fake_ocr)
    result = recognize(path, tmp_path)
    assert result["invoice_number"] == number
    assert result["invoice_date"] == "2026-08-21"
    assert result["total_cents"] == 1234
    assert result["evidence"]["invoice_number"]["source"] == "离线 OCR"
    assert result["evidence"]["invoice_date"]["source"] == "PDF 文字层"


def test_pdf_without_text_and_image_use_offline_recognizer(tmp_path, monkeypatch) -> None:
    pdf = tmp_path / "scan.pdf"
    _pdf(pdf)
    screenshot = tmp_path / "scan.png"
    with Image.new("RGB", (20, 20), "white") as image:
        image.save(screenshot)

    def fake_ocr(image, model_dir) -> str:
        assert image.mode == "RGB"
        assert model_dir == tmp_path
        return "订单详情\n下单时间：2026-07-12\n订单金额：42.40"

    monkeypatch.setattr(recognition, "_ocr_text", fake_ocr)
    for path in (pdf, screenshot):
        result = recognize(path, tmp_path)
        assert result["expense_date"] == "2026-07-12"
        assert result["total_cents"] == 4240
        assert result["evidence"]["total_cents"]["page"] == 1


def test_missing_models_and_broken_pdf_report_recoverable_warnings(tmp_path) -> None:
    screenshot = tmp_path / "scan.png"
    with Image.new("RGB", (20, 20), "white") as image:
        image.save(screenshot)
    result = recognize(screenshot, tmp_path)
    assert result["evidence"] == {}
    assert "离线 OCR 模型缺失" in result["warnings"][0]

    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a PDF")
    result = recognize(broken)
    assert "损坏或加密" in result["warnings"][0]


def test_cancellation_before_first_page_skips_file_read(tmp_path) -> None:
    result = recognize(tmp_path / "absent.pdf", is_cancelled=lambda: True)
    assert result["evidence"] == {}
    assert result["warnings"] == ["识别已取消。"]


@pytest.mark.parametrize("aviation", [False, True])
def test_invoice_totals_follow_layout_instead_of_pdf_text_order(tmp_path, aviation):
    path = tmp_path / "layout.pdf"
    characters = "发票号码开日期电子价税合计小写航空运输客行程单"
    glyphs = {character: chr(65 + index) for index, character in enumerate(characters)}
    chars = "\n".join(f"<{ord(glyph):02X}> <{ord(character):04X}>" for character, glyph in glyphs.items())
    cmap = (
        "/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
        "/CMapName /Totals def\n/CMapType 2 def\n"
        "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        f"{len(glyphs)} beginbfchar\n{chars}\nendbfchar\n"
        "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend"
    )
    def encoded(text):
        return "".join(glyphs.get(c, c) for c in text)
    header = "电子发票航空运输电子客票行程单" if aviation else "电子发票"
    label = "合计" if aviation else "小写"
    x, y = (200, 80) if aviation else (30, 80)
    value_y = 70 if aviation else 80
    # The number is emitted first, so a text-adjacency regex cannot pair it.
    layout = (f"BT /F1 9 Tf 1 0 0 1 220 {value_y} Tm (432.10) Tj\n"
              f"1 0 0 1 25 180 Tm ({encoded(header)}) Tj\n"
              f"1 0 0 1 25 140 Tm ({encoded('发票号码')}:12345678901234567890) Tj\n"
              f"1 0 0 1 {x} {y} Tm ({encoded(label)}) Tj\nET")
    _pdf(path, layout=layout.encode("ascii"), unicode_map=cmap.encode("ascii"))
    result = recognize(path)
    assert result["kind"] == "发票"
    assert result["total_cents"] == 43210
    assert result["evidence"]["total_cents"]["source"] == "PDF 文字层"


def test_missing_invoice_total_triggers_full_page_ocr_without_overwriting_metadata(tmp_path, monkeypatch):
    path = tmp_path / "missing-total.pdf"
    _invoice_pdf(path, "12345678901234567890", amount="")
    def fake_ocr(image, model_dir):
        assert image.height == 700
        return "电子发票\n价税合计：¥36.50\n开票日期：2020-01-01\n发票号码：99999999"
    monkeypatch.setattr(recognition, "_ocr_text", fake_ocr)
    result = recognize(path, tmp_path)
    assert result["total_cents"] == 3650
    assert result["invoice_date"] == "2026-08-21"
    assert result["invoice_number"] == "12345678901234567890"


def test_aviation_invoice_and_combined_taxi_document_classification():
    flight = parse_pages([(1, "电子发票（航空运输电子客票行程单）\n票价 CNY 300.00\n合计 CNY 390.00")])
    assert (flight["kind"], flight["total_cents"]) == ("发票", 39000)
    assert "document_kinds" not in flight
    combined = parse_pages([(1, "电子发票\n价税合计 ¥36.00"), (2, "滴滴行程单\n费用合计 ¥36.00")])
    assert (combined["kind"], combined["total_cents"]) == ("发票", 3600)
    assert combined["document_kinds"] == ["发票", "行程单"]
    assert not any("凭证类型" in warning for warning in combined["warnings"])
    conflict = parse_pages([(1, "电子发票\n价税合计 ¥36.00"), (2, "行程单\n费用合计 ¥38.00")])
    assert conflict["total_cents"] is None
    verification = parse_pages([(1, "电子发票\n当日查验次数：第1次\n查验时间：2026-11-11\n价税合计 ¥36.00")])
    assert verification["kind"] == "发票核验"


def test_combined_document_keeps_recognized_supporting_pages():
    combined = parse_pages([
        (1, "滴滴行程单\n费用合计 ¥36.00"),
        (2, "电子发票\n价税合计 ¥36.00"),
        (3, "付款记录\n付款金额 ¥36.00"),
        (4, "报销说明"),
    ])
    assert combined["kind"] == "发票"
    assert combined["document_kinds"] == ["发票", "行程单", "支付记录", "说明"]
    assert combined["warnings"] == []


@pytest.mark.parametrize("heading", ["滴滴网约车行程单", "滴滴出行行程单（乘客）"])
def test_combined_document_requires_a_separate_itinerary_heading_on_the_invoice_page(heading):
    combined = parse_pages([(1, f"电子发票\n价税合计 ¥36.00\n{heading}\n乘车日2026-10-21")])
    assert combined["document_kinds"] == ["发票", "行程单"]
    invoice = parse_pages([(1, f"电子发票\n价税合计 ¥36.00\n报销时请同时提交{heading}\n行程单（请另附）")])
    assert "document_kinds" not in invoice


@pytest.mark.parametrize("text, title", [
    ("滴滴\n货运", ""),
    ("高德 地图", ""),
    ("高德地图打车", "打车"),
    ("高德行程单\n通行日期：2026-08-04", "过路费"),
    ("滴滴行程单\n下车地点：某某酒店", "打车"),
    ("铁路电子客票\n备注：某某酒店附近", "火车票"),
    ("电子发票\n某某宾馆", "住宿"),
    ("电子发票\n某某民宿", "住宿"),
    ("电子发票\n某某客栈", "住宿"),
])
def test_recognition_keeps_precise_taxi_and_toll_titles(text, title):
    assert parse_pages([(1, text)])["title"] == title


@pytest.mark.parametrize("amount_line, expected", [("￥450", 45000), ("¥451.00", None)])
def test_order_reconciles_paid_price_with_amount_before_label(amount_line, expected):
    result = parse_pages([(1, f"订单信息共7项\n实付价¥450价格明细>\n{amount_line}\n实付款")])
    assert result["kind"] == "订单"
    assert result["paid_cents"] == expected
    assert result["warnings"] == ([] if expected is not None else ["实付金额识别到多个不同值，请核对。"])


@pytest.mark.parametrize("amount_text, expected", [
    ("¥450\n实付款", 45000),
    ("商品金额¥450\n实付款", None),
    ("¥450\n运费\n实付款", None),
    ("¥450\n实付款说明", None),
])
def test_amount_before_paid_label_requires_two_adjacent_standalone_lines(amount_text, expected):
    result = parse_pages([(1, f"订单信息共7项\n{amount_text}")])
    assert result["paid_cents"] == expected


def test_shopping_settlement_uses_order_type_before_payment_time():
    text = (
        "购物结算\n付款时间：2025-12-01\n商品总价¥500\n运费¥10\n优惠¥60\n"
        "实付款¥450\n成交时间：2025-11-30"
    )
    result = parse_pages([(1, text)])
    assert (result["kind"], result["title"], result["paid_cents"]) == ("订单", "采购", 45000)
    assert (result["expense_date"], result["payment_date"]) == ("2025-11-30", "2025-12-01")


@pytest.mark.parametrize("method", ["支付方式", "付款方式"])
def test_wallet_details_with_either_payment_method_label_keep_single_debit(method):
    text = f"账单详情\n-984.00\n交易成功\n支付时间\n2025-12-01\n{method}\n银行卡\n交易详情"
    result = parse_pages([(1, text)])
    assert (result["kind"], result["charged_cents"], result["paid_cents"]) == ("支付记录", 98400, 98400)
    assert result["payment_date"] == "2025-12-01"

    context = parse_pages([(1, f"账单详情\n-984.00\n交易成功\n{method}\n商品总价\n优惠")])
    assert (context["kind"], context["paid_cents"]) == ("支付记录", 98400)

    no_context = parse_pages([(1, f"付款时间：2025-12-01\n-984.00\n{method}")])
    assert no_context["charged_cents"] is no_context["paid_cents"] is None


def test_waybill_details_do_not_double_count_official_shipping_invoice():
    details = parse_pages([(1, "电子发票 — 运单明细\n运单号\n运单金额\n发票号码：12345678901234567890")])
    invoice = parse_pages([(
        1,
        "顺丰电子发票\n发票号码：12345678901234567890\n开票日期：2025-12-01\n"
        "价税合计(小写)¥53.20\n备注：运单明细另附，运单号123456789，运单金额53.20",
    )])
    assert details["kind"] == "运单明细"
    assert invoice["kind"] == "发票"
    assert invoice["total_cents"] == 5320
    assert voucher_total_cents([
        {"kind": details["kind"], "amount_cents": 1200, "invoice_number": details["invoice_number"]},
        {"kind": invoice["kind"], "amount_cents": invoice["total_cents"], "invoice_number": invoice["invoice_number"]},
    ]) == 5320


def test_order_and_wallet_features_not_filename_or_invoice_links():
    order = parse_pages([(1, "订单详情\n已出票\n864\n￥\n出票成功\n订单号：123456789\n申请电子发票")])
    assert (order["kind"], order["total_cents"]) == ("订单", 86400)
    wallet = parse_pages([(1, "全部账单\n微信转账\n-1234.50\n当前状态\n对方已收钱\n支付方式\n零钱\n转账单号：123456789\n申请电子发票")])
    assert wallet["kind"] == "支付记录" and wallet["paid_cents"] == 123450
    income = parse_pages([(1, "微信转账\n+1234.50\n当前状态\n支付方式")])
    assert income["paid_cents"] is None


@pytest.mark.parametrize("method", ["支付方式", "付款方式"])
def test_refund_is_deduplicated_with_net_and_original_evidence(method):
    text = f"交易详情\n-500.00\n当前状态\n已退款(¥20.00)\n退款记录\n已退款¥20.00\n{method}\n零钱"
    result = parse_pages([(1, text)])
    assert (result["charged_cents"], result["refund_cents"], result["paid_cents"]) == (50000, 2000, 48000)
    assert "500.00" in result["evidence"]["paid_cents"]["text"]
    conflicting = parse_pages([(1, text + "\n已退款¥25.00")])
    assert conflicting["paid_cents"] is None
    records_only = parse_pages([(1, "交易详情\n-500.00\n退款记录\n已退款¥20.00\n已退款¥20.00\n支付方式")])
    assert records_only["paid_cents"] is None

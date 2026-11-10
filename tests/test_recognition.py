import json
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from reimbursement import recognition
from reimbursement.recognition import parse_pages, recognize, render_preview


def _pdf(path, *, text: bytes = b"", page_count: int = 1) -> None:
    writer = PdfWriter()
    for _ in range(page_count):
        page = writer.add_blank_page(300, 200)
        if text:
            page[NameObject("/Resources")] = DictionaryObject(
                {
                    NameObject("/Font"): DictionaryObject(
                        {
                            NameObject("/F1"): DictionaryObject(
                                {
                                    NameObject("/Type"): NameObject("/Font"),
                                    NameObject("/Subtype"): NameObject("/Type1"),
                                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                                }
                            )
                        }
                    )
                }
            )
            stream = DecodedStreamObject()
            stream.set_data(b"BT /F1 14 Tf 10 130 Td (" + text + b") Tj ET")
            page.replace_contents(stream)
    writer.write(path)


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

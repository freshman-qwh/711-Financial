"""Read local proofs and suggest fields without changing any user-confirmed values."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import date
from decimal import Decimal
from functools import lru_cache
from hashlib import file_digest
from io import BytesIO
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, TypedDict
from unicodedata import normalize

if TYPE_CHECKING:
    from PIL.Image import Image
    from rapidocr import RapidOCR


class Evidence(TypedDict):
    page: int
    text: str


class Recognition(TypedDict):
    kind: str
    title: str
    invoice_number: str
    order_number: str
    expense_date: str
    invoice_date: str
    payment_date: str
    subtotal_cents: int | None
    tax_cents: int | None
    total_cents: int | None
    paid_cents: int | None
    evidence: dict[str, Evidence]
    warnings: list[str]


DET_MODEL = "ch_PP-OCRv5_det_mobile.onnx"
REC_MODEL = "ch_PP-OCRv5_rec_mobile.onnx"
REC_KEYS = "ppocrv5_dict.txt"
CLS_MODEL = "ch_ppocr_mobile_v2.0_cls_mobile.onnx"
# The distributed PP-OCRv5 recognizer with this hash embeds its character list.
_REC_EMBEDDED_KEYS_SHA256 = "5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5"
MAX_OCR_PDF_PAGES = 30
MAX_IMAGE_PIXELS = 40_000_000
PREVIEW_MAX_SIDE = 1900
OCR_MAX_SIDE = 2800
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
_PDF_LOCK = Lock()  # PDFium calls must be serialized across all documents.
_OCR_LOCK = Lock()  # RapidOCR's reusable engine mutates its call configuration.
_GAP = r"[\s:：=]{0,16}"
_CURRENCY = r"(?:人民币[ \t]*)?[¥][ \t\n]{0,8}"
_UNIT = r"(?:[ \t]*\((?:元|人民币)\))?"
_AMOUNT = r"([-+]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,12})(?:\.[0-9]{1,2})?)(?![0-9.,:／/%‰\-]|[ \t]*[%‰])"
_DATE = (
    r"(?<![0-9])(?P<year>20[0-9]{2})"
    r"(?:[ \t]*(?:年|[-./])[ \t]*(?P<month>[0-9]{1,2})"
    r"[ \t]*(?:月|[-./])[ \t]*(?P<day>[0-9]{1,2})[ \t]*日?"
    r"|(?P<compact_month>[0-9]{2})(?P<compact_day>[0-9]{2}))(?![0-9])"
)
_DATE_FIELDS = {
    "expense_date": r"行程起止日期|行程开始日期|行程日期|乘车日期|乘车时间|上车时间|出行日期|出行时间|"
    r"用车时间|发车时间|通行日期|通行时间|订单时间|下单时间|成交时间|入住日期|入住时间|交易日期|交易时间|费用日期",
    "invoice_date": r"开票日期|开具日期|开票时间|开具时间",
    "payment_date": r"支付日期|付款日期|支付时间|付款时间",
}
_MONEY_FIELDS = {
    "subtotal_cents": r"(?:不含税|未税)(?:总?金额|合计)|金额\(不含税\)",
    "tax_cents": r"合计税额|税额合计|税额",
    "paid_cents": r"实付(?:金额|款)?|实际(?:支付|付款)(?:金额)?|实付款|支付金额|付款金额",
}
_FIELD_LABELS = {
    "kind": "凭证类型",
    "invoice_number": "发票号码",
    "order_number": "订单号",
    "expense_date": "费用日期",
    "invoice_date": "开票日期",
    "payment_date": "支付日期",
    "subtotal_cents": "未税金额",
    "tax_cents": "税额",
    "total_cents": "凭证合计",
    "paid_cents": "实付金额",
}
_KIND_PATTERNS = (
    ("发票核验", r"发票(?:查验|核验)|查验结果"),
    ("行程单", r"(?:网约车|打车|电子|出租车|出租汽车)?行程单|行程明细|行程信息单"),
    ("发票", r"(?:全电|电子|数电|增值税(?:专用|普通)?)(?:\([^)]{0,25}\))?发票|发票\((?:电子|数电)\)|"
     r"发票号码.{0,40}开票日期"),
    ("水单", r"酒店水单|住宿水单|酒店账单|宾客账单"),
    ("车票", r"铁路电子客票|电子客票|铁路车票|购票信息单|火车票"),
    ("支付记录", r"支付记录|付款记录|支付凭证|转账成功|交易详情"),
    ("订单", r"订单详情|订单信息"),
    ("支付记录", r"支付成功|付款成功|支付时间|付款时间"),
    ("订单", r"订单号|下单时间"),
    ("运单明细", r"运单明细|物流详情"),
    ("说明", r"情况说明|费用说明|报销说明"),
)
_TITLE_PATTERNS = (
    ("打车", r"网约车|打车|滴滴出行|高德出行|出租汽车|出租车|乘车服务"),
    ("住宿", r"住宿服务|入住日期|入住时间|住宿水单|酒店水单"),
    ("过路费", r"通行费|过路费|通行时间"),
)


def _read_image(path: Path, max_side: int) -> Image:
    from PIL import Image, ImageOps

    with Image.open(path) as source:
        if source.format not in {"JPEG", "PNG"}:
            raise ValueError("图片格式不受支持，请使用 JPG 或 PNG。")
        if source.width * source.height > MAX_IMAGE_PIXELS:
            raise ValueError("图片尺寸过大，请缩小后重试。")
        image = ImageOps.exif_transpose(source)
        image.thumbnail((max_side, max_side))
        if "A" in image.getbands() or "transparency" in image.info:
            alpha_image = image.convert("RGBA")
            background = Image.new("RGB", alpha_image.size, "white")
            background.paste(alpha_image, mask=alpha_image.getchannel("A"))
            return background
        return image.convert("RGB")


def _read_pdf_page(path: Path, page: int, max_side: int, *, read_text: bool) -> tuple[str, Image | None, int]:
    import pypdfium2 as pdfium

    with _PDF_LOCK, closing(pdfium.PdfDocument(path)) as document:
        page_count = len(document)
        if not 0 <= page < page_count:
            raise IndexError("PDF 页码超出范围。")
        with closing(document[page]) as pdf_page:
            if read_text:
                with closing(pdf_page.get_textpage()) as text_page:
                    text = text_page.get_text_bounded()
                if _has_text_layer(text):
                    return text, None, page_count
            width, height = pdf_page.get_size()
            scale = min(3.5, max_side / max(width, height))
            with closing(pdf_page.render(scale=scale)) as bitmap:
                return "", bitmap.to_pil().convert("RGB"), page_count


def _has_text_layer(text: str) -> bool:
    # Scanned files can contain only a page number or a short watermark.
    readable = sum(character.isalnum() for character in text)
    return readable >= 16 and text.count("\ufffd") < readable / 3


def render_preview(path: Path, page: int = 0) -> tuple[bytes, int]:
    """Return a scaled PNG preview and total page count for a local proof."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        _, image, page_count = _read_pdf_page(path, page, PREVIEW_MAX_SIDE, read_text=False)
        assert image is not None
    elif suffix in _IMAGE_SUFFIXES:
        if page != 0:
            raise IndexError("图片只有一页。")
        image = _read_image(path, PREVIEW_MAX_SIDE)
        page_count = 1
    else:
        raise ValueError("仅支持 PDF、JPG 和 PNG。")

    with image, BytesIO() as buffer:
        image.save(buffer, format="PNG")
        return buffer.getvalue(), page_count


@lru_cache(maxsize=1)
def _ocr_engine(model_dir: Path) -> RapidOCR:
    detector = model_dir / DET_MODEL
    recognizer = model_dir / REC_MODEL
    classifier = model_dir / CLS_MODEL
    dictionary = model_dir / REC_KEYS
    if not detector.is_file() or not recognizer.is_file():
        raise FileNotFoundError("离线 OCR 模型缺失，请检查随包文件，或手工填写。")
    if not dictionary.is_file():
        with recognizer.open("rb") as model:
            has_embedded_dictionary = file_digest(model, "sha256").hexdigest() == _REC_EMBEDDED_KEYS_SHA256
        if not has_embedded_dictionary:
            raise FileNotFoundError("离线 OCR 字典缺失，请检查随包文件，或手工填写。")

    from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR

    params = {
        "Global.use_cls": classifier.is_file(),
        "Global.log_level": "error",
        "Global.model_root_dir": str(model_dir),
        "Global.max_side_len": OCR_MAX_SIDE,
        "EngineConfig.onnxruntime.intra_op_num_threads": 2,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Det.ocr_version": OCRVersion.PPOCRV5,
        "Det.model_type": ModelType.MOBILE,
        "Det.lang_type": LangDet.CH,
        "Det.model_path": str(detector),
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Rec.ocr_version": OCRVersion.PPOCRV5,
        "Rec.model_type": ModelType.MOBILE,
        "Rec.lang_type": LangRec.CH,
        "Rec.model_path": str(recognizer),
    }
    if dictionary.is_file():
        params["Rec.rec_keys_path"] = str(dictionary)
    if classifier.is_file():
        params["Cls.engine_type"] = EngineType.ONNXRUNTIME
        params["Cls.model_path"] = str(classifier)
    return RapidOCR(params=params)


def _ocr_text(image: Image, model_dir: Path | None) -> str:
    if model_dir is None:
        raise FileNotFoundError("离线 OCR 模型未配置，可手工填写。")
    with _OCR_LOCK:
        result = _ocr_engine(model_dir.resolve())(image)
        return "\n".join(result.txts or ())


def _clean(text: str) -> str:
    text = normalize("NFKC", text).replace("\r\n", "\n").replace("\r", "\n")
    # PDF text and OCR sometimes insert spaces between characters of a label.
    return re.sub(r"(?<=[\u3400-\u9fff])[ \t]+(?=[\u3400-\u9fff])", "", text)


def _matches(page: int, text: str, pattern: str) -> Iterable[tuple[re.Match[str], Evidence]]:
    for match in re.finditer(pattern, text):
        yield match, {"page": page, "text": " ".join(match.group().split())[:140]}


def _cents(value: str) -> int:
    return int(Decimal(value.replace(",", "")) * 100)


def _as_date(match: re.Match[str]) -> str:
    month = match["month"] or match["compact_month"]
    day = match["day"] or match["compact_day"]
    try:
        return date(int(match["year"]), int(month), int(day)).isoformat()
    except ValueError:
        return ""


def _kind(page: int, text: str) -> tuple[str, Evidence] | None:
    for kind, pattern in _KIND_PATTERNS:
        match = next(iter(_matches(page, text, pattern)), None)
        if match is not None:
            return kind, match[1]
    return None


def _page_values(page: int, text: str) -> Iterable[tuple[str, str | int, Evidence]]:
    kind = _kind(page, text)
    if kind is not None:
        yield "kind", *kind
    for title, pattern in _TITLE_PATTERNS:
        match = next(iter(_matches(page, text, pattern)), None)
        if match is not None:
            yield "title", title, match[1]
            break

    number_patterns = {
        "invoice_number": r"发票(?:号码|编号|号)" + _GAP + r"((?:[0-9][ \t]?){8,30})(?![0-9])",
        "order_number": r"订单(?:号码|编号|号)" + _GAP + r"([A-Za-z0-9][A-Za-z0-9-]{5,39})(?![A-Za-z0-9-])",
    }
    for field, pattern in number_patterns.items():
        for match, source in _matches(page, text, pattern):
            yield field, re.sub(r"[ \t]+", "", match[1]), source

    for field, labels in _DATE_FIELDS.items():
        for match, source in _matches(page, text, rf"(?:{labels}){_GAP}{_DATE}"):
            value = _as_date(match)
            if value:
                yield field, value, source

    for field, labels in _MONEY_FIELDS.items():
        for match, source in _matches(page, text, rf"(?:{labels}){_UNIT}{_GAP}(?:{_CURRENCY})?{_AMOUNT}"):
            yield field, _cents(match[1]), source

    # Printed invoices often put the two currency values after a single 合计 label.
    if kind is not None and kind[0] == "发票":
        for match, source in _matches(page, text, rf"(?<!价税)合计{_GAP}{_CURRENCY}{_AMOUNT}\s+{_CURRENCY}{_AMOUNT}"):
            yield "subtotal_cents", _cents(match[1]), source
            yield "tax_cents", _cents(match[2]), source
        # Some PDF text layers list table labels before the values. Accept the
        # summary only when all three currency values are visible and reconcile.
        if "价税合计" in text and "小写" in text:
            values = list(_matches(page, text, rf"{_CURRENCY}{_AMOUNT}"))
            if len(values) == 3:
                subtotal, tax, gross = (_cents(match[1]) for match, _ in values)
                if subtotal + tax == gross:
                    yield "subtotal_cents", subtotal, values[0][1]
                    yield "tax_cents", tax, values[1][1]
                    yield "total_cents", gross, values[2][1]

    gross_patterns = [
        rf"价税合计{_GAP}(?:\(小写\){_GAP})?(?:{_CURRENCY})?{_AMOUNT}",
        rf"价税合计[^\d]{{0,90}}?\(?小写\)?{_GAP}(?:{_CURRENCY})?{_AMOUNT}",
    ]
    if kind is not None:
        if kind[0] in {"发票", "发票核验"}:
            gross_patterns.append(rf"\(?小写\)?{_GAP}(?:{_CURRENCY})?{_AMOUNT}")
        elif kind[0] in {"行程单", "订单", "水单", "车票"}:
            gross_patterns.append(
                rf"(?:行程总金额|行程金额|费用合计|金额合计|订单总额|订单金额|合计金额|总金额|总费用|票价|合计)"
                rf"{_UNIT}{_GAP}(?:{_CURRENCY})?{_AMOUNT}"
            )
        elif kind[0] == "支付记录":
            for match, source in _matches(page, text, rf"(?:支付|付款)成功{_GAP}{_CURRENCY}{_AMOUNT}"):
                yield "paid_cents", _cents(match[1]), source
    for pattern in gross_patterns:
        for match, source in _matches(page, text, pattern):
            yield "total_cents", _cents(match[1]), source


def parse_pages(pages: Iterable[tuple[int, str]]) -> Recognition:
    """Parse page-local candidates conservatively and retain their short evidence."""
    candidates: dict[str, dict[str | int, Evidence]] = {}
    for page, text in pages:
        for field, value, source in _page_values(page, _clean(text)):
            candidates.setdefault(field, {}).setdefault(value, source)

    result = Recognition(
        kind="",
        title="",
        invoice_number="",
        order_number="",
        expense_date="",
        invoice_date="",
        payment_date="",
        subtotal_cents=None,
        tax_cents=None,
        total_cents=None,
        paid_cents=None,
        evidence={},
        warnings=[],
    )
    for field, values in candidates.items():
        if len(values) > 1:
            if field in _FIELD_LABELS:
                result["warnings"].append(f"{_FIELD_LABELS[field]}识别到多个不同值，请核对。")
            continue
        value, source = next(iter(values.items()))
        result[field] = value
        result["evidence"][field] = source
    return result


def recognize(
    path: Path,
    model_dir: Path | None = None,
    *,
    is_cancelled: Callable[[], bool] | None = None,
) -> Recognition:
    """Read local PDF or image pages and return JSON-compatible OCR suggestions."""
    suffix = path.suffix.lower()
    pages: list[tuple[int, str]] = []
    warnings: list[str] = []
    if suffix not in _IMAGE_SUFFIXES and suffix != ".pdf":
        result = parse_pages(())
        result["warnings"].append("仅支持 PDF、JPG 和 PNG。")
        return result

    page = 0
    page_count = 1
    model_missing = False
    while page < min(page_count, MAX_OCR_PDF_PAGES):
        if is_cancelled is not None and is_cancelled():
            warnings.append("识别已取消。")
            break

        try:
            if suffix == ".pdf":
                text, image, page_count = _read_pdf_page(path, page, OCR_MAX_SIDE, read_text=True)
            else:
                text, image = "", _read_image(path, OCR_MAX_SIDE)
        except Exception:
            warnings.append(f"第 {page + 1} 页无法读取，请检查文件是否损坏或加密。")
            break

        if image is not None:
            with image:
                if not model_missing:
                    try:
                        text = _ocr_text(image, model_dir)
                    except FileNotFoundError as exc:
                        warnings.append(str(exc))
                        model_missing = True
                    except Exception:
                        warnings.append(f"第 {page + 1} 页图像识别失败，可手工填写。")
        if text.strip():
            pages.append((page + 1, text))
        page += 1

    if page_count > MAX_OCR_PDF_PAGES:
        warnings.append(f"单个 PDF 最多识别前 {MAX_OCR_PDF_PAGES} 页，其余页面可手工核对。")
    result = parse_pages(pages)
    result["warnings"].extend(warnings)
    if not result["evidence"] and not result["warnings"]:
        result["warnings"].append("未识别出可用字段，可手工填写。")
    return result


def smoke_test(model_dir: Path) -> Recognition:
    """Run real offline recognition on a synthetic Windows invoice image."""
    from os import environ

    from PIL import Image, ImageDraw, ImageFont

    font_dir = Path(environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    font_path = next((font_dir / name for name in ("msyh.ttc", "simhei.ttf") if (font_dir / name).is_file()), None)
    if font_path is None:
        raise RuntimeError("离线识别验证需要 Windows 中文字体。")
    font = ImageFont.truetype(str(font_path), size=58)
    with Image.new("RGB", (1200, 420), "white") as image:
        draw = ImageDraw.Draw(image)
        draw.text((64, 52), "电子发票", font=font, fill="black")
        draw.text((64, 156), "开票日期：2026年11月06日", font=font, fill="black")
        draw.text((64, 260), "价税合计：¥247.58", font=font, fill="black")
        result = parse_pages(((1, _ocr_text(image, model_dir)),))
    if result["kind"] != "发票" or result["total_cents"] != 24758:
        raise RuntimeError("离线 OCR 未能识别合成发票的类型和金额。")
    return result


if __name__ == "__main__":
    from argparse import ArgumentParser
    from json import dumps

    parser = ArgumentParser(description="使用合成发票验证离线 OCR")
    parser.add_argument("model_dir", type=Path)
    args = parser.parse_args()
    print(dumps(smoke_test(args.model_dir), ensure_ascii=False, indent=2))

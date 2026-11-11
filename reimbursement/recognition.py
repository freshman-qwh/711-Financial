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
from itertools import chain
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, NotRequired, TypedDict
from unicodedata import normalize

if TYPE_CHECKING:
    from PIL.Image import Image
    from pypdfium2 import PdfPage, PdfTextPage
    from rapidocr import RapidOCR


class Evidence(TypedDict):
    page: int
    text: str
    source: NotRequired[str]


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
    charged_cents: int | None
    refund_cents: int | None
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
PREVIEW_MAX_ZOOM_SIDE = 3800
OCR_MAX_SIDE = 2800
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
_PDF_LOCK = Lock()  # PDFium calls must be serialized across all documents.
_OCR_LOCK = Lock()  # RapidOCR's reusable engine mutates its call configuration.
_GAP = r"[\s:：=]{0,16}"
_CURRENCY = r"(?:人民币[ \t]*)?(?:¥|CNY|RMB)[ \t\n]{0,8}"
_UNIT = r"(?:[ \t]*\((?:元|人民币)\))?"
_AMOUNT = r"([-+]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,12})(?:\.[0-9]{1,2})?)(?![0-9.,:／/%‰\-]|[ \t]*[%‰])"
_DATE = (
    r"(?<![0-9])(?P<year>20[0-9]{2})"
    r"(?:[ \t]*(?:年|[-./])[ \t]*(?P<month>[0-9]{1,2})"
    r"[ \t]*(?:月|[-./])[ \t]*(?P<day>[0-9]{1,2})[ \t]*日?"
    r"|(?P<compact_month>[0-9]{2})(?P<compact_day>[0-9]{2}))(?![0-9])"
)
_INVOICE_LABELS = {
    "invoice_number": ("发票号码", "发票编号", "发票号"),
    "invoice_date": ("开票日期", "开具日期", "开票时间", "开具时间", "填开日期"),
}
_INVOICE_NUMBER = r"((?:[0-9][ \t]?){8,30})(?![0-9])"
_DATE_FIELDS = {
    "expense_date": r"行程起止日期|行程开始日期|行程日期|乘车日期|乘车时间|上车时间|出行日期|出行时间|"
    r"用车时间|发车时间|通行日期|通行时间|订单时间|下单时间|成交时间|入住日期|入住时间|交易日期|交易时间|费用日期",
    "invoice_date": "|".join(_INVOICE_LABELS["invoice_date"]),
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
    "charged_cents": "原支付金额",
    "refund_cents": "退款金额",
}
_KIND_PATTERNS = (
    ("发票核验", r"发票(?:查验|核验)|查验结果|当日查验次数|查验时间|national-invoice-check"),
    ("发票", r"(?:全电|电子|数电|增值税(?:专用|普通)?)(?:\([^)]{0,25}\))?发票|发票\((?:电子|数电)\)|"
     r"发票号码.{0,40}开票日期"),
    ("行程单", r"(?:网约车|打车|电子|出租车|出租汽车)?行程单|行程明细|行程信息单"),
    ("水单", r"酒店水单|住宿水单|酒店账单|宾客账单"),
    ("车票", r"铁路电子客票|电子客票|铁路车票|购票信息单|火车票"),
    ("支付记录", r"支付记录|付款记录|支付凭证|转账成功|交易详情|微信转账|转账单号|对方已收钱"),
    ("订单", r"订单详情|订单信息"),
    ("支付记录", r"支付成功|付款成功|支付时间|付款时间"),
    ("订单", r"订单号|下单时间"),
    ("运单明细", r"运单明细|物流详情"),
    ("说明", r"情况说明|费用说明|报销说明"),
)
_TITLE_PATTERNS = (
    ("机票", r"航空运输电子客票|航班号|已出票"),
    ("打车", r"网约车|打车|滴滴出行|高德出行|出租汽车|出租车|乘车服务"),
    ("住宿", r"住宿服务|入住日期|入住时间|住宿水单|酒店水单"),
    ("过路费", r"通行费|过路费|通行时间"),
)

type PageValue = tuple[str, str | int, Evidence]
type PageBounds = tuple[float, float, float, float]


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


def _render_pdf_image(
    page: PdfPage,
    max_side: int,
    *,
    scale_limit: float = 3.5,
    metadata: list[PageBounds] | None = None,
) -> Image:
    width, height = page.get_size()
    scale = min(scale_limit, max_side / max(width, height))
    with closing(page.render(scale=scale)) as bitmap, bitmap.to_pil() as image:
        if metadata is None:
            return image.convert("RGB")
        if metadata:
            # Convert from PDF canvas coordinates so rotated and cropped pages
            # use the same layout as the bitmap seen in the preview.
            position = bitmap.get_posconv(page)
            corners = [
                position.to_bitmap(x, y)
                for left, bottom, right, top in metadata
                for x, y in ((left, bottom), (right, top))
            ]
            xs, ys = zip(*corners)
            crop = (
                max(0, min(xs)), max(0, min(ys)),
                min(image.width, max(xs)), min(image.height, max(ys)),
            )
        else:
            # The document is an invoice, but its header labels have no text boxes.
            crop = (0, 0, image.width, max(1, round(image.height * 0.35)))
        with image.crop(crop) as header:
            return header.convert("RGB")


def _read_pdf_page(path: Path, page: int) -> tuple[list[PageValue], Image | None, set[str] | None, int]:
    import pypdfium2 as pdfium

    with _PDF_LOCK, closing(pdfium.PdfDocument(path)) as document:
        page_count = len(document)
        if not 0 <= page < page_count:
            raise IndexError("PDF 页码超出范围。")
        with closing(document[page]) as pdf_page, closing(pdf_page.get_textpage()) as text_page:
            text = _clean(text_page.get_text_bounded())
            if not _has_text_layer(text):
                return [], _render_pdf_image(pdf_page, OCR_MAX_SIDE), None, page_count

            values = list(_page_values(page + 1, text))
            located, regions = _invoice_geometry(page + 1, text_page, pdf_page.get_bbox(), text)
            located.extend(_amount_geometry(page + 1, text_page, pdf_page.get_bbox(), text))
            located_fields = {field for field, _, _ in located}
            values = [candidate for candidate in values if candidate[0] not in located_fields]
            values.extend(located)
            is_invoice = any(field == "kind" and value in {"发票", "发票核验"} for field, value, _ in values)
            targets = set(_INVOICE_LABELS) if is_invoice else set(regions)
            if is_invoice:
                targets.add("total_cents")
            missing = targets - {field for field, _, _ in values}
            image = None
            if missing:
                bounds = [bound for field in missing for bound in regions[field]] if missing <= regions.keys() else []
                image = _render_pdf_image(pdf_page, OCR_MAX_SIDE, metadata=None if "total_cents" in missing else bounds)
            return _with_source(values, "PDF 文字层"), image, missing, page_count


def _has_text_layer(text: str) -> bool:
    # Scanned files can contain only a page number or a short watermark.
    readable = sum(character.isalnum() for character in text)
    return readable >= 16 and text.count("\ufffd") < readable / 3


def render_preview(path: Path, page: int = 0, *, max_side: int = PREVIEW_MAX_SIDE) -> tuple[bytes, int]:
    """Return a scaled PNG preview and total page count for a local proof."""
    max_side = max(1, min(max_side, PREVIEW_MAX_ZOOM_SIDE))
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import pypdfium2 as pdfium

        with _PDF_LOCK, closing(pdfium.PdfDocument(path)) as document:
            page_count = len(document)
            if not 0 <= page < page_count:
                raise IndexError("PDF 页码超出范围。")
            with closing(document[page]) as pdf_page:
                scale_limit = 3.5 if max_side <= PREVIEW_MAX_SIDE else float("inf")
                image = _render_pdf_image(pdf_page, max_side, scale_limit=scale_limit)
    elif suffix in _IMAGE_SUFFIXES:
        if page != 0:
            raise IndexError("图片只有一页。")
        image = _read_image(path, max_side)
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


def _invoice_geometry(
    page: int, text_page: PdfTextPage, page_bounds: PageBounds, text: str
) -> tuple[list[PageValue], dict[str, list[PageBounds]]]:
    from pypdfium2 import PdfiumError

    page_left, page_bottom, page_right, page_top = page_bounds
    values: list[PageValue] = []
    regions: dict[str, list[PageBounds]] = {}
    for field, labels in _INVOICE_LABELS.items():
        seen: set[int] = set()
        for label in labels:
            if label not in text:
                continue
            with closing(text_page.search(label)) as search:
                while occurrence := search.get_next():
                    index, length = occurrence
                    if index in seen:
                        continue
                    seen.add(index)
                    try:
                        boxes = [text_page.get_charbox(i) for i in range(index, index + length)]
                    except PdfiumError:
                        continue
                    left = min(box[0] for box in boxes)
                    bottom = min(box[1] for box in boxes)
                    right = max(box[2] for box in boxes)
                    top = max(box[3] for box in boxes)
                    height = top - bottom
                    # A label split across rows does not define a safe right-hand field.
                    if not 0 < height <= right - left:
                        continue
                    row_bottom = max(page_bottom, bottom - height * 0.2)
                    row_top = min(page_top, top + height * 0.2)
                    row_right = min(page_right, right + height * 36)
                    if right + 0.2 >= row_right:
                        continue
                    regions.setdefault(field, []).append(
                        (max(page_left, left - height), max(page_bottom, bottom - height * 0.45),
                         row_right, min(page_top, top + height * 0.45))
                    )
                    raw = _clean(text_page.get_text_bounded(right + 0.2, row_bottom, row_right, row_top))
                    field_text = raw.strip(" \t\r\n:：=")
                    pattern = _INVOICE_NUMBER if field == "invoice_number" else _DATE
                    match = re.fullmatch(pattern, field_text)
                    if match is None:
                        continue
                    value = re.sub(r"[ \t]+", "", match[1]) if field == "invoice_number" else _as_date(match)
                    if value:
                        values.append((field, value, {"page": page, "text": f"{label}：{field_text}"}))
    return values, regions


def _amount_geometry(page: int, text_page: PdfTextPage, page_bounds: PageBounds, text: str) -> list[PageValue]:
    """Read the total next to its label, independently of PDF object order."""
    from pypdfium2 import PdfiumError

    aviation = "航空运输电子客票" in text
    if "发票" not in text:
        return []
    left_edge, bottom_edge, right_edge, top_edge = page_bounds
    values = []
    for label in (("合计",) if aviation else ("小写",)):
        with closing(text_page.search(label)) as search:
            while occurrence := search.get_next():
                index, length = occurrence
                try:
                    boxes = [text_page.get_charbox(i) for i in range(index, index + length)]
                except PdfiumError:
                    continue
                left, bottom = min(b[0] for b in boxes), min(b[1] for b in boxes)
                right, top = max(b[2] for b in boxes), max(b[3] for b in boxes)
                height = top - bottom
                if not 0 < height <= right - left:
                    continue
                if aviation:
                    bounds = (max(left_edge, left - height * .4), max(bottom_edge, bottom - height * 2.2),
                              min(right_edge, left + height * 15), bottom - height * .15)
                else:
                    bounds = (right + .1, max(bottom_edge, bottom - height * .4),
                              right_edge, min(top_edge, top + height * .4))
                raw = _clean(text_page.get_text_bounded(*bounds)).strip()
                match = re.fullmatch(rf"[\s)）:：]*(?:{_CURRENCY})?{_AMOUNT}\s*", raw)
                if match:
                    values.append(("total_cents", _cents(match[1]), {
                        "page": page, "text": f"{label}：{raw}",
                    }))
    return values


def _kind(page: int, text: str) -> tuple[str, Evidence] | None:
    for kind, pattern in _KIND_PATTERNS:
        match = next(iter(_matches(page, text, pattern)), None)
        if match is not None:
            if (kind == "发票" and re.search(r"订单详情|交易详情|全部账单|微信转账", text)
                    and not any(label in text for label in _INVOICE_LABELS["invoice_number"])):
                # A purchase/payment screen may offer an electronic-invoice link.
                continue
            return kind, match[1]
    return None


def _page_values(page: int, text: str) -> Iterable[PageValue]:
    kind = _kind(page, text)
    if kind is not None:
        yield "kind", *kind
    for title, pattern in _TITLE_PATTERNS:
        match = next(iter(_matches(page, text, pattern)), None)
        if match is not None:
            yield "title", title, match[1]
            break

    number_patterns = {
        "invoice_number": rf"(?:{'|'.join(_INVOICE_LABELS['invoice_number'])}){_GAP}{_INVOICE_NUMBER}",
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
            if "航空运输电子客票" in text:
                gross_patterns.append(rf"合计{_GAP}{_CURRENCY}{_AMOUNT}")
        elif kind[0] in {"行程单", "订单", "水单", "车票"}:
            gross_patterns.append(
                rf"(?:行程总金额|行程金额|费用合计|金额合计|订单总额|订单金额|合计金额|总金额|总费用|票价|合计)"
                rf"{_UNIT}{_GAP}(?:{_CURRENCY})?{_AMOUNT}"
            )
            if kind[0] == "订单":
                # Issued flight orders put their total immediately under the
                # header/status; the small currency glyph may be missed by OCR.
                gross_patterns.append(rf"订单详情\s+已出票\s+(?:{_CURRENCY})?{_AMOUNT}(?=\s|$)")
        elif kind[0] == "支付记录":
            for match, source in _matches(page, text, rf"(?:支付|付款)成功{_GAP}{_CURRENCY}{_AMOUNT}"):
                yield "paid_cents", _cents(match[1]), source
            yield from _payment_values(page, text)
    for pattern in gross_patterns:
        for match, source in _matches(page, text, pattern):
            yield "total_cents", _cents(match[1]), source


def _payment_values(page: int, text: str) -> Iterable[PageValue]:
    """Read debit-style wallet statements, keeping refund evidence separate."""
    if "支付方式" not in text or not re.search(r"当前状态|交易详情|账单详情", text):
        return
    debits = {}
    for match, source in _matches(page, text, rf"(?m)^[ \t]*-(?:{_CURRENCY})?{_AMOUNT}[ \t]*$"):
        cents = _cents(match[1])
        if cents >= 0:
            debits[cents] = source
            yield "charged_cents", cents, source
    if len(debits) != 1:
        return
    charged, source = next(iter(debits.items()))
    if "退款" not in text:
        yield "paid_cents", charged, source
        return
    refunds = {}
    for match, refund_source in _matches(page, text, rf"已退款[ \t\n:(]{{0,8}}{_CURRENCY}{_AMOUNT}"):
        cents = _cents(match[1])
        refunds[cents] = refund_source
        yield "refund_cents", cents, refund_source
    yield "warning", "账单含退款，请核对退款是否完整；识别明细保留原支付和退款金额。", source
    summary_refunds = {
        _cents(match[1])
        for match, _ in _matches(page, text, rf"当前状态{_GAP}已退款[ \t\n:(]{{0,8}}{_CURRENCY}{_AMOUNT}")
    }
    # Only the statement's status summary can establish a refund total.
    # Equal amounts in separate refund records need not be the same refund.
    if len(refunds) == 1 and summary_refunds == set(refunds):
        refund = next(iter(refunds))
        if 0 <= refund <= charged:
            yield "paid_cents", charged - refund, {
                "page": page, "text": f"原支付 {charged / 100:.2f} - 已退款 {refund / 100:.2f} = {(charged - refund) / 100:.2f}",
            }


def parse_pages(pages: Iterable[tuple[int, str]]) -> Recognition:
    """Parse page-local candidates conservatively and retain their short evidence."""
    return _resolve_values(chain.from_iterable(_page_values(page, _clean(text)) for page, text in pages))


def _with_source(values: Iterable[PageValue], source: str) -> list[PageValue]:
    return [(field, value, {**evidence, "source": source}) for field, value, evidence in values]


def _resolve_values(values: Iterable[PageValue]) -> Recognition:
    candidates: dict[str, dict[str | int, Evidence]] = {}
    for field, value, source in values:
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
        charged_cents=None,
        refund_cents=None,
        evidence={},
        warnings=[],
    )
    for field, values in candidates.items():
        if field == "warning":
            result["warnings"].extend(values)
            continue
        if field == "kind" and set(values) == {"发票", "行程单"}:
            result["kind"] = "发票"
            result["evidence"]["kind"] = values["发票"]
            continue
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
    values: list[PageValue] = []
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
                page_values, image, ocr_fields, page_count = _read_pdf_page(path, page)
            else:
                page_values, image, ocr_fields = [], _read_image(path, OCR_MAX_SIDE), None
        except Exception:
            warnings.append(f"第 {page + 1} 页无法读取，请检查文件是否损坏或加密。")
            break

        values.extend(page_values)
        if image is not None:
            with image:
                if not model_missing:
                    try:
                        text = _ocr_text(image, model_dir)
                        ocr_values = _page_values(page + 1, _clean(text))
                        if ocr_fields is not None:
                            ocr_values = (candidate for candidate in ocr_values if candidate[0] in ocr_fields)
                        values.extend(_with_source(ocr_values, "离线 OCR"))
                    except FileNotFoundError as exc:
                        warnings.append(str(exc))
                        model_missing = True
                    except Exception:
                        warnings.append(f"第 {page + 1} 页图像识别失败，可手工填写。")
        page += 1

    if page_count > MAX_OCR_PDF_PAGES:
        warnings.append(f"单个 PDF 最多识别前 {MAX_OCR_PDF_PAGES} 页，其余页面可手工核对。")
    result = _resolve_values(values)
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

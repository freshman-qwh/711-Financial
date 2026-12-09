"""Read local proofs and suggest fields without changing any user-confirmed values."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import date
from decimal import Decimal
from functools import lru_cache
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
    document_kinds: NotRequired[list[str]]
    title: str
    invoice_number: str
    order_number: str
    expense_date: str
    expense_date_candidates: NotRequired[list[str]]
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


DET_MODEL = "PP-OCRv6_det_small.onnx"
REC_MODEL = "PP-OCRv6_rec_small.onnx"
REC_KEYS = "ppocrv6_dict.txt"
CLS_MODEL = "ch_ppocr_mobile_v2.0_cls_mobile.onnx"
MAX_OCR_PDF_PAGES = 30
MAX_IMAGE_PIXELS = 40_000_000
PREVIEW_MAX_SIDE = 1900
PREVIEW_MAX_ZOOM_SIDE = 3800
OCR_MAX_SIDE = 2800
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
_PDF_LOCK = Lock()  # PDFium calls must be serialized across all documents.
_OCR_LOCK = Lock()  # RapidOCR's reusable engine mutates its call configuration.
_GAP = r"[\s:：=]{0,16}"
_INLINE_GAP = r"[ \t:：=]{0,16}"
_CURRENCY_LABEL = r"(?:人民币[ \t]*)?(?:¥|CNY|RMB)"
_CURRENCY = rf"{_CURRENCY_LABEL}[ \t\n]{{0,8}}"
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
    "expense_date": r"行程起止日期|行程开始日期|行程日期|(?:乘车|发车|入住)(?:日期|时间|日)|上车时间|"
    r"(?:出行|通行|订单|下单|成交|交易)(?:日期|时间)|用车时间|费用日期",
    "invoice_date": "|".join(_INVOICE_LABELS["invoice_date"]),
    "payment_date": r"支付日期|付款日期|支付时间|付款时间",
}
_TOLL_CONTEXT = r"通行费|过路费|通行(?:日期|时间)[起止]"
_TOLL_DATE_LABELS = (
    (
        "toll_start_date",
        r"通行(?:(?:日期|时间)(?:起始|起|开始)|(?:起始|开始)(?:日期|时间))|(?:入口|入站|进站|驶入)(?:日期|时间)",
        r"通行(?:起始|开始)|(?:入口|入站|进站|驶入)(?:收费站)?",
    ),
    ("toll_date", r"通行(?:日期|时间)", r"通行"),
    (
        "toll_end_date",
        r"通行(?:(?:日期|时间)(?:止|结束)|结束(?:日期|时间))|(?:出口|出站|驶出)(?:日期|时间)",
        r"通行结束|(?:出口|出站|驶出)(?:收费站)?",
    ),
)
_CLOCK = r"[ \t]+(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?(?![0-9:])"
_AVIATION_TICKET = "航空运输电子客票"
_AVIATION_DATE_LABELS = r"(?:乘机|起飞)(?:日期|时间|日)|航班(?:日期|时间)"
_OTHER_AVIATION_DATE_PREFIX = r"开票|开具|填开|出票|出具|签发|打印|购买|预订|退票|改签|申请|支付|到达|抵达|降落"
_FLIGHT_NUMBER = r"(?<![A-Za-z0-9])(?:[A-Z][A-Z0-9]|[0-9][A-Z])[ \t]*[0-9]{2,4}(?![A-Za-z0-9-])"
_FLIGHT_ROW_DATE = rf"(?=20[0-9]{{2}}[ \t]*(?:年|[-./])){_DATE}"
_MONEY_FIELDS = {
    "subtotal_cents": r"(?:不含税|未税)(?:总?金额|合计)|金额\(不含税\)",
    "tax_cents": r"合计税额|税额合计|税额",
    "paid_cents": r"实付(?:金额|价|款)?|实际(?:支付|付款)(?:金额)?|支付金额|付款金额",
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
_PAYMENT_METHOD = r"支付方式|付款方式"
_SHOPPING_TOTAL = r"商品总价|商品合计"
_SHOPPING_PAID = r"实付款|实付金额|实付价"
_WAYBILL_TITLE = r"(?m)(?:^[ \t]*(?:顺丰|[\u3400-\u9fff]{0,10}(?:快递|速运|物流))?|电子发票[ \t—–:/-]*)运单明细"
_ITINERARY_TITLE = r"(?:网约车|打车|电子|出租车|出租汽车)?行程单|行程明细|行程信息单"
_SEPARATE_ITINERARY_TITLE = (
    rf"(?m)^[ \t]*(?:(?:滴滴|高德)(?:出行)?[ \t]*)?(?:{_ITINERARY_TITLE})"
    r"[ \t]*(?:\((?:乘客|旅客|报销|电子)(?:联|版)?\))?[ \t]*$"
)

# Each rule has a primary label and any other evidence that must occur on the page.
_KIND_PATTERNS = (
    ("发票核验", r"发票(?:查验|核验)|查验结果|当日查验次数|查验时间|national-invoice-check", ()),
    ("运单明细", _WAYBILL_TITLE, (r"运单号", r"运单金额|寄件日期|寄件时间|寄件人|收件人")),
    ("发票", r"(?:全电|电子|数电|增值税(?:专用|普通)?)(?:\([^)]{0,25}\))?发票|发票\((?:电子|数电)\)|"
     r"发票号码.{0,40}开票日期", ()),
    ("行程单", _ITINERARY_TITLE, ()),
    ("水单", r"酒店水单|住宿水单|酒店账单|宾客账单", ()),
    ("车票", r"铁路电子客票|电子客票|铁路车票|购票信息单|火车票", ()),
    ("支付记录", r"账单详情", (r"交易成功|当前状态|已退款", _PAYMENT_METHOD)),
    ("支付记录", r"支付记录|付款记录|支付凭证|转账成功|微信转账|转账单号|对方已收钱", ()),
    ("订单", _SHOPPING_TOTAL, (rf"{_SHOPPING_PAID}|成交(?:时间|日期)|运费|优惠",)),
    ("订单", _SHOPPING_PAID, (r"成交(?:时间|日期)", r"运费|优惠")),
    ("支付记录", r"交易详情", ()),
    ("订单", r"订单详情|订单信息", ()),
    ("支付记录", r"支付成功|付款成功|支付时间|付款时间", ()),
    ("订单", r"订单号|下单时间", ()),
    ("运单明细", r"运单明细|物流详情", ()),
    ("说明", r"情况说明|费用说明|报销说明", ()),
)
_TITLE_PATTERNS = (
    ("机票", rf"{_AVIATION_TICKET}|航班号|已出票"),
    ("打车", r"网约车|打车|出租汽车|出租车|乘车服务"),
    ("住宿", r"住宿服务|入住(?:日期|时间|日)|住宿水单|酒店水单"),
    ("过路费", r"通行费|过路费|通行日期|通行时间"),
    ("火车票", r"铁路电子客票|铁路车票|火车票"),
    ("打车", r"滴滴(?!\s*货运)|高德(?!\s*地图)"),
    ("住宿", r"酒店|宾馆|住宿|民宿|客栈"),
    ("采购", rf"{_SHOPPING_TOTAL}|购物结算|采购|(?:淘宝|天猫|京东|拼多多)订单"),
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
    if not all(path.is_file() for path in (detector, recognizer, classifier)):
        raise FileNotFoundError("离线 OCR 模型缺失，请检查随包文件，或手工填写。")
    if not dictionary.is_file():
        raise FileNotFoundError("离线 OCR 字典缺失，请检查随包文件，或手工填写。")

    from rapidocr import RapidOCR

    return RapidOCR(params={
        "Global.use_cls": True,
        "Global.log_level": "error",
        "Global.model_root_dir": str(model_dir),
        "Global.max_side_len": OCR_MAX_SIDE,
        "Det.ocr_version": "PP-OCRv6",
        "Det.model_type": "small",
        "Det.model_path": str(detector),
        "Rec.ocr_version": "PP-OCRv6",
        "Rec.model_type": "small",
        "Rec.model_path": str(recognizer),
        "Rec.rec_keys_path": str(dictionary),
        "Cls.ocr_version": "PP-OCRv4",
        "Cls.model_path": str(classifier),
    })


def _ocr_text(image: Image, model_dir: Path | None) -> str:
    if model_dir is None:
        raise FileNotFoundError("离线 OCR 模型未配置，可手工填写。")
    with _OCR_LOCK:
        result = _ocr_engine(model_dir.resolve())(
            image, return_word_box=False, return_single_char_box=False
        )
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


def _matching_dates(page: int, text: str, pattern: str) -> Iterable[tuple[str, Evidence]]:
    for match, source in _matches(page, text, pattern):
        value = _as_date(match)
        if value:
            yield value, source


def _toll_dates(page: int, text: str) -> Iterable[PageValue]:
    # A two-column table can put both headings on their own line before the row.
    for header in re.finditer(r"(?m)^[ \t]*通行日期起[ \t]*通行日期止[ \t]*\n([^\n]+)", text):
        dates = list(_matching_dates(page, header[1], _DATE))
        if len(dates) == 2:
            value, source = dates[0]
            yield "toll_start_date", value, {**source, "text": f"通行日期起：{source['text']}"}

    for field, labels, adjacent in _TOLL_DATE_LABELS:
        # Cross a line break only for a standalone label. A label after one
        # timestamp does not describe the date at the start of the next row.
        patterns = (
            rf"(?:(?:{labels}){_INLINE_GAP}|(?m:^[ \t]*)(?:{labels}){_GAP}){_DATE}",
            rf"(?:(?:{adjacent}){_INLINE_GAP}|(?m:^[ \t]*)(?:{adjacent}){_GAP}){_DATE}{_CLOCK}",
            rf"(?m)^[ \t]*{_DATE}{_CLOCK}{_INLINE_GAP}(?:{labels}|{adjacent})(?=[ \t:：]|$)",
            rf"(?m)^[ \t]*{_DATE}{_CLOCK}[ \t]*\n[ \t]*(?:{labels}|{adjacent})[ \t:：]*$",
        )
        for pattern in patterns:
            for value, source in _matching_dates(page, text, pattern):
                yield field, value, source


def _aviation_dates(page: int, text: str) -> Iterable[PageValue]:
    dated_flights = list(_matching_dates(page, text, rf"(?:{_AVIATION_DATE_LABELS}){_GAP}{_DATE}"))
    for row in text.splitlines():
        if re.search(_FLIGHT_NUMBER, row) is None or re.search(
            rf"(?:{_OTHER_AVIATION_DATE_PREFIX})(?:日期|时间)|发票号|订单(?:号|编号)|客票号|证件号|护照号", row
        ):
            continue
        dates = {value for value, _ in _matching_dates(page, row, _FLIGHT_ROW_DATE)}
        if len(dates) == 1:
            dated_flights.append((dates.pop(), {"page": page, "text": f"航班行：{' '.join(row.split())[:130]}"}))
    if dated_flights:
        for value, source in dated_flights:
            yield "expense_date", value, source
        return

    for match, source in _matches(page, text, rf"(?m)^[ \t]*日期{_GAP}{_DATE}"):
        previous = text[:match.start()].rstrip().rsplit("\n", 1)[-1]
        if re.search(rf"(?:{_OTHER_AVIATION_DATE_PREFIX})[ \t:：=]*$", previous):
            continue
        value = _as_date(match)
        if value:
            yield "expense_date", value, source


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

    aviation = _AVIATION_TICKET in text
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
    for kind, pattern, context in _KIND_PATTERNS:
        match = next(iter(_matches(page, text, pattern)), None)
        if match is None or any(re.search(required, text) is None for required in context):
            continue
        if (kind == "发票" and re.search(r"订单详情|订单信息|交易详情|全部账单|账单详情|微信转账", text)
                and not any(label in text for label in _INVOICE_LABELS["invoice_number"])):
            # A purchase/payment screen may offer an electronic-invoice link.
            continue
        return kind, match[1]
    return None


def _page_values(page: int, text: str) -> Iterable[PageValue]:
    kind = _kind(page, text)
    if kind is not None:
        yield "kind", *kind
        if kind[0] == "发票":
            itinerary = next(iter(_matches(page, text, _SEPARATE_ITINERARY_TITLE)), None)
            if itinerary is not None:
                yield "kind", "行程单", itinerary[1]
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

    business_dates = []
    if _AVIATION_TICKET in text:
        business_dates = list(_aviation_dates(page, text))
    elif re.search(_TOLL_CONTEXT, text):
        business_dates = list(_toll_dates(page, text))
    yield from business_dates
    for field, labels in _DATE_FIELDS.items():
        if field == "expense_date" and business_dates:
            continue
        for value, source in _matching_dates(page, text, rf"(?:{labels}){_GAP}{_DATE}"):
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
            if _AVIATION_TICKET in text:
                gross_patterns.append(rf"合计{_GAP}{_CURRENCY}{_AMOUNT}")
        elif kind[0] in {"行程单", "订单", "水单", "车票"}:
            gross_patterns.append(
                rf"(?:行程总金额|行程金额|费用合计|金额合计|订单总额|订单金额|合计金额|总金额|总费用|票价|合计)"
                rf"{_UNIT}{_GAP}(?:{_CURRENCY})?{_AMOUNT}"
            )
            if kind[0] == "订单":
                for match, source in _matches(
                    page, text, rf"(?m)^[ \t]*{_CURRENCY_LABEL}[ \t]*{_AMOUNT}[ \t]*\n[ \t]*实付款[ \t]*:?[ \t]*$"
                ):
                    yield "paid_cents", _cents(match[1]), source
                # Issued flight orders put their total immediately under the
                # status, sometimes followed by the details chevron.
                gross_patterns.append(rf"订单详情\s+已出票\s+(?:{_CURRENCY})?{_AMOUNT}(?=\s|$|>[ \t]*(?:\n|$))")
        elif kind[0] == "支付记录":
            for match, source in _matches(page, text, rf"(?:支付|付款)成功{_GAP}{_CURRENCY}{_AMOUNT}"):
                yield "paid_cents", _cents(match[1]), source
            yield from _payment_values(page, text)
    for pattern in gross_patterns:
        for match, source in _matches(page, text, pattern):
            yield "total_cents", _cents(match[1]), source


def _payment_values(page: int, text: str) -> Iterable[PageValue]:
    """Read debit-style wallet statements, keeping refund evidence separate."""
    if not re.search(_PAYMENT_METHOD, text) or not re.search(r"当前状态|交易详情|账单详情", text):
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

    # The start and end of one toll passage can fall on different days.
    toll_dates = [candidates.pop(field, {}) for field, _, _ in _TOLL_DATE_LABELS]
    best_toll_dates = next((dates for dates in toll_dates if dates), None)
    if best_toll_dates:
        candidates.setdefault("expense_date", {}).update(best_toll_dates)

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
        if field == "kind" and {"发票", "行程单"} <= values.keys():
            result["kind"] = "发票"
            result["document_kinds"] = list(dict.fromkeys(("发票", "行程单", *map(str, values))))
            result["evidence"]["kind"] = values["发票"]
            continue
        if len(values) > 1:
            if field == "expense_date":
                result["expense_date_candidates"] = sorted(str(value) for value in values)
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

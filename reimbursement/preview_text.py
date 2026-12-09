"""Read selectable text and its geometry for one preview page."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from math import ceil, isfinite
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from . import recognition

if TYPE_CHECKING:
    from PIL.Image import Image
    from pypdfium2 import PdfPage


type TextPoint = tuple[float, float]
type OcrWord = tuple[str, float, Iterable[TextPoint] | None]


@dataclass(frozen=True, slots=True)
class TextGlyph:
    start: int
    end: int
    points: tuple[TextPoint, ...]


@dataclass(frozen=True, slots=True)
class PreviewText:
    text: str
    glyphs: tuple[TextGlyph, ...]
    source: Literal["pdf", "ocr", "none"]


_EMPTY = PreviewText("", (), "none")


def _normalized_quad(
    points: Iterable[TextPoint], width: int, height: int,
) -> tuple[TextPoint, ...] | None:
    normalized = tuple((float(x) / width, float(y) / height) for x, y in points)
    if len(normalized) != 4 or not all(isfinite(v) for point in normalized for v in point):
        return None
    clipped = tuple((max(0.0, min(1.0, x)), max(0.0, min(1.0, y))) for x, y in normalized)
    xs, ys = zip(*clipped)
    if min(xs) == max(xs) or min(ys) == max(ys):
        return None
    return clipped


def _pdf_text(page: PdfPage) -> PreviewText:
    from pypdfium2 import PdfiumError, PdfPosConv, raw

    # Match the dimensions passed by render_preview to PDFium. The converter
    # includes the page's crop box and intrinsic rotation.
    width, height = page.get_size()
    scale = min(3.5, recognition.PREVIEW_MAX_SIDE / max(width, height))
    bitmap_width, bitmap_height = ceil(width * scale), ceil(height * scale)
    position = PdfPosConv(page, (0, 0, bitmap_width, bitmap_height, 0))
    characters = []
    glyphs = []
    with closing(page.get_textpage()) as text_page:
        count = text_page.count_chars()
        for index in range(count):
            codepoint = raw.FPDFText_GetUnicode(text_page, index)
            # PDFium can expose supplementary characters as two UTF-16 entries
            # sharing one box. Use one Python character and that original box.
            if 0xD800 <= codepoint <= 0xDBFF and index + 1 < count:
                low = raw.FPDFText_GetUnicode(text_page, index + 1)
                if 0xDC00 <= low <= 0xDFFF:
                    codepoint = 0x10000 + ((codepoint - 0xD800) << 10) + low - 0xDC00
            if not codepoint or 0xD800 <= codepoint <= 0xDFFF or codepoint > 0x10FFFF:
                continue
            char = chr(codepoint)
            if char.isspace():
                characters.append(char)
                continue
            try:
                left, bottom, right, top = text_page.get_charbox(index)
            except PdfiumError:
                continue
            points = _normalized_quad(
                (position.to_bitmap(x, y) for x, y in (
                    (left, top), (right, top), (right, bottom), (left, bottom),
                )),
                bitmap_width, bitmap_height,
            )
            if points is not None:
                glyphs.append(TextGlyph(len(characters), len(characters) + 1, points))
                characters.append(char)
    return PreviewText("".join(characters), tuple(glyphs), "pdf") if glyphs else _EMPTY


def _ocr_preview_text(image: Image, model_dir: Path | None) -> PreviewText:
    if model_dir is None:
        raise FileNotFoundError("离线 OCR 模型未配置，无法识别图片中的文字。")
    with recognition._OCR_LOCK:
        result = recognition._ocr_engine(model_dir.resolve())(
            image, return_word_box=True, return_single_char_box=True,
        )
    lines = tuple(result.txts or ())
    if not lines:
        return _EMPTY

    line_boxes = getattr(result, "boxes", None)
    if line_boxes is None or len(line_boxes) != len(lines):
        return _EMPTY
    groups_by_text = defaultdict(list)
    for words in result.word_results or ():
        groups_by_text["".join(word[0] for word in words)].append(words)
    start = 0
    glyphs = []
    width, height = image.size
    for line, box in zip(lines, line_boxes, strict=True):
        line_points = _normalized_quad(box, width, height)
        if line.strip() and line_points is not None:
            # The engine omits spaces and sometimes whole rows from word_results.
            # Match text and location so repeated rows cannot steal each other's boxes.
            groups = groups_by_text.get("".join(line.split()), [])
            for index, words in enumerate(groups):
                characters = _ocr_line_glyphs(line, words, start, line_points, width, height)
                if characters:
                    glyphs.extend(characters)
                    groups.pop(index)
                    break
            else:
                glyphs.append(TextGlyph(start, start + len(line), line_points))
        start += len(line) + 1  # newline in the copied text
    return PreviewText("\n".join(lines), tuple(glyphs), "ocr") if glyphs else _EMPTY


def _ocr_line_glyphs(
    line: str, words: Iterable[OcrWord], start: int,
    line_points: tuple[TextPoint, ...], width: int, height: int,
) -> list[TextGlyph]:
    glyphs = []
    end = 0
    for word, _, box in words:
        offset = line.find(word, end)
        points = _normalized_quad(box, width, height) if box is not None else None
        if offset < 0 or points is None:
            return []
        end = offset + len(word)
        glyphs.append(TextGlyph(start + offset, start + end, points))
    if not glyphs:
        return []
    xs, ys = zip(*line_points)
    x = sum(p[0] for glyph in glyphs for p in glyph.points) / (4 * len(glyphs))
    y = sum(p[1] for glyph in glyphs for p in glyph.points) / (4 * len(glyphs))
    return glyphs if min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys) else []


def extract_preview_text(
    path: Path, page: int, model_dir: Path | None, *, force_ocr: bool = False,
) -> PreviewText:
    """Return copyable text and normalized glyph positions in preview order."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdfium2 import PdfDocument

        with recognition._PDF_LOCK, closing(PdfDocument(path)) as document:
            if not 0 <= page < len(document):
                raise IndexError("PDF 页码超出范围。")
            with closing(document[page]) as pdf_page:
                if not force_ocr:
                    native = _pdf_text(pdf_page)
                    if native.glyphs:
                        return native
                image = recognition._render_pdf_image(pdf_page, recognition.OCR_MAX_SIDE)
    elif suffix in recognition._IMAGE_SUFFIXES:
        if page != 0:
            raise IndexError("图片只有一页。")
        image = recognition._read_image(path, recognition.OCR_MAX_SIDE)
    else:
        raise ValueError("仅支持 PDF、JPG 和 PNG。")

    with image:
        return _ocr_preview_text(image, model_dir)

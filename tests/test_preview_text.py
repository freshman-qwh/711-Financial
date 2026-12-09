from contextlib import closing
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdfium2 import PdfDocument

from reimbursement import recognition
from reimbursement.preview_text import extract_preview_text
from test_recognition import _pdf


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_pdf_text_geometry_matches_visible_bitmap_and_keeps_whitespace(tmp_path, rotation):
    source = BytesIO()
    _pdf(source, layout=b"BT /F1 14 Tf 25 130 Td (INV 89.50) Tj 0 -20 Td (Next) Tj ET")
    writer = PdfWriter()
    page = writer.add_page(PdfReader(source).pages[0])
    page.rotate(rotation)
    page.cropbox.lower_left = (10, 20)
    page.cropbox.upper_right = (250, 180)
    path = tmp_path / "invoice.pdf"
    writer.write(path)
    original = path.read_bytes()

    result = extract_preview_text(path, 0, None)

    assert result.source == "pdf"
    assert set(result.text.split("\r\n")) == {"INV 89.50", "Next"}
    assert [result.text[g.start:g.end] for g in result.glyphs] == list("".join(result.text.split()))
    assert path.read_bytes() == original
    with closing(PdfDocument(path)) as document, closing(document[0]) as rendered:
        with closing(rendered.render(scale=3.5)) as bitmap, closing(rendered.get_textpage()) as text_page:
            assert result.text == text_page.get_text_range()
            converter = bitmap.get_posconv(rendered)
            for glyph in result.glyphs:
                x = round(sum(x for x, _ in glyph.points) / 4 * bitmap.width)
                y = round(sum(y for _, y in glyph.points) / 4 * bitmap.height)
                px, py = converter.to_page(x, y)
                index = text_page.get_index(px, py, 0.0, 0.0)
                assert index == glyph.start


@pytest.mark.parametrize("suffix", [".png", ".jpg", ".pdf"])
def test_raster_text_preserves_ocr_spaces_and_maps_character_boxes(tmp_path, monkeypatch, suffix):
    path = tmp_path / f"receipt{suffix}"
    with Image.new("RGB", (120, 60), "white") as image:
        if suffix == ".jpg":
            exif = Image.Exif()
            exif[274] = 6  # The preview reads JPEGs with the orientation applied.
            image.save(path, exif=exif)
        else:
            image.save(path)
    first_line = ((0.1, 0.1), (0.9, 0.1), (0.9, 0.4), (0.1, 0.4))
    second_line = ((0.1, 0.5), (0.9, 0.5), (0.9, 0.9), (0.1, 0.9))
    character = ((0.2, 0.6), (0.3, 0.6), (0.3, 0.8), (0.2, 0.8))

    def ocr(image, *, return_word_box, return_single_char_box):
        assert return_word_box and return_single_char_box
        assert recognition._OCR_LOCK.locked() and not recognition._PDF_LOCK.locked()
        width, height = image.size
        if suffix == ".jpg":
            assert (width, height) == (60, 120)
        else:
            assert width > height
        line_quads = tuple(tuple((x * width, y * height) for x, y in line) for line in (first_line, second_line))
        char_quad = tuple((x * width, y * height) for x, y in character)
        return SimpleNamespace(
            txts=("A B", "A B"), boxes=line_quads,
            # The two rows read the same, but only the second has character boxes.
            word_results=((("A", 1.0, char_quad), ("B", 1.0, char_quad)),),
        )

    monkeypatch.setattr(recognition, "_ocr_engine", lambda model_dir: ocr)

    result = extract_preview_text(path, 0, tmp_path)

    assert result.source == "ocr"
    assert result.text == "A B\nA B"
    assert [result.text[g.start:g.end] for g in result.glyphs] == ["A B", "A", "B"]
    for actual, expected in zip(result.glyphs[1].points, character, strict=True):
        assert actual == pytest.approx(expected)


def test_blank_image_is_not_selectable(tmp_path, monkeypatch):
    path = tmp_path / "blank.png"
    with Image.new("RGB", (20, 20), "white") as image:
        image.save(path)
    monkeypatch.setattr(
        recognition, "_ocr_engine", lambda path: lambda *args, **kwargs: SimpleNamespace(txts=None),
    )

    result = extract_preview_text(path, 0, tmp_path)

    assert result.source == "none"
    assert result.text == ""
    assert result.glyphs == ()


def test_recognized_text_without_geometry_does_not_make_whole_image_selectable(tmp_path, monkeypatch):
    path = tmp_path / "receipt.png"
    with Image.new("RGB", (120, 60), "white") as image:
        image.save(path)
    monkeypatch.setattr(
        recognition, "_ocr_engine", lambda path: lambda *args, **kwargs: SimpleNamespace(txts=("No box",)),
    )

    result = extract_preview_text(path, 0, tmp_path)

    assert result.source == "none"
    assert result.glyphs == ()


def test_force_ocr_can_find_raster_text_on_pdf_page_with_native_text(tmp_path, monkeypatch):
    scan, overlay = BytesIO(), BytesIO()
    with Image.new("RGB", (300, 200), "white") as image:
        image.save(scan, format="PDF", resolution=72)
    _pdf(overlay, text=b"Page 1")
    writer = PdfWriter()
    page = writer.add_page(PdfReader(scan).pages[0])
    page.merge_page(PdfReader(overlay).pages[0])
    path = tmp_path / "mixed.pdf"
    writer.write(path)
    box = ((10, 20), (30, 20), (30, 40), (10, 40))
    monkeypatch.setattr(
        recognition, "_ocr_engine", lambda path: lambda *args, **kwargs:
        SimpleNamespace(txts=("Scan",), boxes=(box,), word_results=()),
    )

    native = extract_preview_text(path, 0, None)
    raster = extract_preview_text(path, 0, tmp_path, force_ocr=True)

    assert (native.source, native.text) == ("pdf", "Page 1")
    assert (raster.source, raster.text) == ("ocr", "Scan")


def test_pdf_supplementary_unicode_character_uses_one_selection_span(tmp_path):
    path = tmp_path / "rare-character.pdf"
    _pdf(
        path, text=b"AB", unicode_map=(
            b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            b"/CMapName /Rare def\n/CMapType 2 def\n"
            b"1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
            b"2 beginbfchar\n<41> <D840DC00>\n<42> <7968>\nendbfchar\n"
            b"endcmap\nCMapName currentdict /CMap defineresource pop\nend end"
        ),
    )

    result = extract_preview_text(path, 0, None)

    assert result.text == "\U00020000票"
    assert [(glyph.start, glyph.end) for glyph in result.glyphs] == [(0, 1), (1, 2)]

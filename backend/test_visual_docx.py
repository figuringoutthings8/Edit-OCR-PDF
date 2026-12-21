from pathlib import Path
from subprocess import CompletedProcess
from zipfile import ZipFile
from xml.etree import ElementTree as ET

import pytest
from docx import Document as WordDocument
from PIL import Image, ImageDraw

import app as converter
import faithful_docx as visual_converter


def fake_ocr_data(text="OCR transcript words"):
    words = text.split()
    return {
        "text": words, "conf": ["95"] * len(words),
        "left": [100 + i * 80 for i in range(len(words))], "top": [250] * len(words),
        "width": [70] * len(words), "height": [24] * len(words),
        "block_num": [1] * len(words), "par_num": [1] * len(words), "line_num": [1] * len(words),
    }


def test_page_artwork_preserves_logo_watermark_signature_and_footer_with_editable_letterhead_and_date(tmp_path, monkeypatch):
    raster = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((30, 20, 80, 40), fill="black")
    draw.rectangle((120, 10, 160, 30), fill=(30, 100, 190))  # logo artwork
    draw.rectangle((100, 35, 170, 50), fill="black")  # date just above body boundary
    draw.line((25, 150, 70, 150), fill=(240, 150, 90), width=2)  # colored watermark crosses the body line
    draw.rectangle((30, 140, 60, 160), fill="black")  # printed glyph occludes part of the watermark
    draw.point((29, 150), fill=(160, 160, 160))  # antialiased edge of body text
    draw.point((27, 150), fill=(170, 170, 170))  # adjacent artwork beyond the cleanup fringe
    draw.rectangle((70, 140, 95, 160), fill=(170, 170, 170))
    draw.line([(110, 185), (120, 178), (130, 192), (140, 180), (150, 190)], fill="black", width=3)  # handwritten signature
    draw.rectangle((30, 270, 80, 290), fill="black")
    page = tmp_path / "features.png"
    raster.save(page)
    data = {
        "text": ["LETTERHEAD", "12/01/2025", "BODYTEXT", "FOOTER"],
        "conf": ["95", "95", "95", "95"],
        "left": [30, 100, 30, 30], "top": [20, 35, 140, 270],
        "width": [50, 70, 65, 50], "height": [20, 15, 20, 20],
        "block_num": [1, 1, 1, 1], "par_num": [1, 1, 1, 1], "line_num": [1, 4, 2, 3],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [text for _, text, _, _, _ in lines] == ["LETTERHEAD", "12/01/2025", "BODYTEXT"]
    assert min(cleaned.getpixel((40, 30))) > 150  # horizontal letterhead copy is cleaned for editing
    assert cleaned.getpixel((130, 20)) == (30, 100, 190)  # logo artwork remains unchanged
    assert cleaned.getpixel((40, 280)) == (0, 0, 0)  # footer remains unchanged
    assert cleaned.getpixel((80, 150)) == (170, 170, 170)  # light watermark survives
    assert cleaned.getpixel((29, 150)) != (160, 160, 160)  # antialiased text fringe is cleaned
    assert cleaned.getpixel((65, 150)) == (240, 150, 90)  # colored watermark touching glyphs survives cleanup
    assert cleaned.getpixel((27, 150)) == (170, 170, 170)  # nearby non-text detail is preserved
    assert cleaned.getpixel((110, 185)) == (0, 0, 0)  # handwritten signature remains unchanged
    assert min(cleaned.getpixel((45, 150))) > 150  # OCR body glyph is cleaned for editing
    assert min(cleaned.getpixel((110, 40))) > 150  # date above body is cleaned for editing


def test_horizontal_letterhead_text_is_editable_without_cleaning_logo_artwork(tmp_path, monkeypatch):
    image = Image.new("RGB", (200, 200), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((5, 5, 25, 18), fill="black")  # logo word stays part of the raster artwork
    draw.rectangle((35, 6, 150, 18), fill="black")  # horizontal title is cleaned for editable OCR
    page = tmp_path / "letterhead.png"
    image.save(page)
    data = {
        "text": ["Logo", "Hotel", "View", "Nepal", "Body", "Footer"],
        "conf": ["95"] * 6,
        "left": [5, 35, 70, 105, 30, 30],
        "top": [5, 6, 6, 6, 70, 190],
        "width": [20, 30, 30, 45, 40, 50],
        "height": [13, 12, 12, 12, 12, 8],
        "block_num": [1, 1, 1, 1, 2, 3],
        "par_num": [1, 2, 2, 2, 1, 1],
        "line_num": [1, 1, 1, 1, 1, 1],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [text for _, text, _, _, _ in lines] == ["Hotel", "View", "Nepal", "Body"]
    assert cleaned.getpixel((10, 10)) == (0, 0, 0)
    assert min(cleaned.getpixel((40, 10))) > 150


def test_ocr_line_layout_fits_sample_text_to_its_detected_width_and_stays_on_page():
    text = "This is to certify that Mr. Prabesh Kuikel, worked as a waiter and senior waiter in our company for four"
    dpi = 300
    image_width, image_height = round(592 * dpi / 72), round(826 * dpi / 72)
    box = tuple(round(value * dpi / 72) for value in (67.34, 215.45, 538.28, 227.22))

    x, y, width, height, font_size = visual_converter.fit_ocr_textbox(
        box, text, 592, 826, image_width, image_height
    )

    assert x == pytest.approx(67.34, abs=0.1)
    assert y == pytest.approx(215.45, abs=0.1)
    assert x + width <= 592
    assert width == pytest.approx(538.28 - 67.34, abs=0.2)
    assert font_size == pytest.approx(9.5, abs=0.05)  # modestly larger while staying close to the ~9 pt source
    assert height >= font_size


def test_ocr_corrects_an_isolated_bar_misread_as_the_pronoun_i():
    prose = [(10, 100, 14, 120, "|"), (20, 100, 60, 120, "highly"), (70, 100, 130, 120, "recommend"), (140, 100, 190, 120, "him")]
    corrected = visual_converter._correct_isolated_vertical_bar(prose)
    assert corrected[0][4] == "I"

    table = [(10, 100, 14, 120, "|"), (20, 100, 60, 120, "123"), (70, 100, 130, 120, "456")]
    assert visual_converter._correct_isolated_vertical_bar(table)[0][4] == "|"


def test_ocr_line_font_uses_visible_glyph_height_without_legacy_shrink_factor():
    _x, _y, _width, _height, font_size = visual_converter.fit_ocr_textbox(
        (10, 10, 900, 20), "OK", 1000, 1000, 1000, 1000
    )
    assert font_size == pytest.approx(10.5)


def test_page_fit_preserves_edge_padding_proportions_for_mixed_source_dimensions():
    cases = [(600, 800), (1200, 500), (2200, 1000), (1000, 2500)]
    fitted = [visual_converter.fit_page_to_word_limits(width, height) for width, height in cases]
    assert fitted[0] == (600, 800)
    assert fitted[1] == (1200, 500)
    for index in (2, 3):
        assert max(fitted[index]) == pytest.approx(22 * 72)
        assert fitted[index][0] / fitted[index][1] == pytest.approx(cases[index][0] / cases[index][1])


@pytest.mark.parametrize(
    ("source_name", "adapter"),
    [("letter.pdf", None), ("letter.docx", "office"), ("scan.png", "image"), ("letter.txt", "text")],
)
def test_visual_docx_normalizes_supported_inputs_to_pdf_before_ocr(tmp_path, monkeypatch, source_name, adapter):
    source = tmp_path / source_name
    source.write_bytes(b"sample input")
    normalized_pdf = tmp_path / "normalized.pdf"
    output = tmp_path / "result.docx"
    calls = []

    def make_pdf(input_path, out_dir, *args):
        calls.append((adapter, input_path.suffix, args))
        return normalized_pdf

    if adapter == "office":
        monkeypatch.setattr(converter, "office_convert", lambda path, out, target: make_pdf(path, out, target))
    elif adapter == "image":
        monkeypatch.setattr(converter, "image_to_pdf", lambda path, out: make_pdf(path, out))
    elif adapter == "text":
        monkeypatch.setattr(converter, "text_to_pdf", lambda path, out: make_pdf(path, out))
    monkeypatch.setattr(converter, "get_pdf_page_count", lambda *_args: 1)
    monkeypatch.setattr(converter, "pdf_to_visual_docx", lambda pdf, *_args: output if pdf == normalized_pdf or pdf == source else None)

    converted, metadata = converter.convert(source, tmp_path, "visual-docx", 300, "eng", False)

    assert converted == output
    assert metadata is None
    if adapter:
        assert calls and calls[0][0] == adapter
    else:
        assert calls == []


def test_lines_in_the_same_ocr_paragraph_share_a_consistent_font_size(tmp_path, monkeypatch):
    source = tmp_path / "paragraph.pdf"
    source.write_bytes(b"mock source")
    page = tmp_path / "paragraph.png"
    Image.new("RGB", (600, 900), "white").save(page)
    paragraph_key = (1, 1)
    lines = [
        ((80, 150, 180, 174), "First", "202020", paragraph_key, (1, 1, 1)),
        ((190, 150, 260, 174), "line", "202020", paragraph_key, (1, 1, 1)),
        ((80, 185, 200, 209), "Second", "202020", paragraph_key, (1, 1, 2)),
        ((210, 185, 280, 209), "line", "202020", paragraph_key, (1, 1, 2)),
    ]
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda *_args: (Image.new("RGB", (600, 900), "white"), lines))

    output = visual_converter.pdf_to_faithful_docx(source, [page], tmp_path, 300, "eng", page_sizes_pt=[(144, 216)])
    with ZipFile(output) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    ns = {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "v": "urn:schemas-microsoft-com:vml",
    }
    font_sizes = [node.get(f"{{{ns['w']}}}val") for node in root.findall(".//w:txbxContent//w:sz", ns)]
    assert len(font_sizes) == 4
    assert len(set(font_sizes)) == 1
    shapes = root.findall(".//v:shape", ns)
    styles = [shape.get("style") for shape in shapes if shape.get("id", "").startswith("EditableOCRFlow")]
    assert len(styles) == 1
    vml_textboxes = root.findall(".//v:textbox", ns)
    assert len(vml_textboxes) == 1
    assert "mso-fit-shape-to-text:t" in vml_textboxes[0].get("style", "")
    assert len(vml_textboxes[0].findall(".//w:p", ns)) == 2
    assert all(node.get(f"{{{ns['w']}}}line") is None for node in vml_textboxes[0].findall(".//w:spacing", ns))
    assert styles[0].startswith("position:absolute;margin-left:0pt;margin-top:0pt;width:144.000pt;height:216.000pt")


def test_uppercase_heading_is_bold_as_a_line_without_adding_a_duplicate_underline(tmp_path, monkeypatch):
    source = tmp_path / "heading.pdf"
    source.write_bytes(b"mock source")
    page = tmp_path / "heading.png"
    Image.new("RGB", (600, 900), "white").save(page)
    paragraph_key = (1, 1)
    line_key = (1, 1, 1)
    words = ["TO", "WHOM", "IT", "MAY", "CONCERN"]
    lines = [
        ((80 + index * 55, 250, 125 + index * 55, 275), word, "202020", paragraph_key, line_key)
        for index, word in enumerate(words)
    ]
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda *_args: (Image.new("RGB", (600, 900), "white"), lines))

    output = visual_converter.pdf_to_faithful_docx(source, [page], tmp_path, 300, "eng", page_sizes_pt=[(144, 216)])
    with ZipFile(output) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    heading = " ".join(" ".join(node.text or "" for node in root.findall(".//w:t", ns)).split())
    assert "TO WHOM IT MAY CONCERN" in heading
    assert len(root.findall(".//w:txbxContent//w:b", ns)) == len(words)
    assert root.findall(".//w:txbxContent//w:u", ns) == []


def test_faithful_docx_keeps_each_mixed_dimension_page_full_bleed(tmp_path, monkeypatch):
    source = tmp_path / "mixed-pages.pdf"
    source.write_bytes(b"mock source")
    page_specs = [((600, 800), (600.0, 800.0)), ((1200, 500), (1200.0, 500.0)), ((600, 300), (2200.0, 1000.0))]
    pages = []
    for index, ((width, height), _) in enumerate(page_specs, start=1):
        path = tmp_path / f"mixed-{index}.png"
        Image.new("RGB", (width, height), "white").save(path)
        pages.append(path)
    monkeypatch.setattr(visual_converter, "_clean_and_ocr_page", lambda path, *_args: (Image.open(path).convert("RGB"), []))

    output = visual_converter.pdf_to_faithful_docx(
        source, pages, tmp_path, 300, "eng", page_sizes_pt=[size for _, size in page_specs]
    )
    document = WordDocument(output)
    actual = [(round(section.page_width.pt, 2), round(section.page_height.pt, 2)) for section in document.sections]
    assert actual == [(600.0, 800.0), (1200.0, 500.0), (1584.0, round(1584 * 1000 / 2200, 2))]
    with ZipFile(output) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    ns = {"wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"}
    extents = [element.attrib for element in root.findall(".//wp:anchor/wp:extent", ns)]
    assert len(extents) == 3
    assert int(extents[-1]["cx"]) / int(extents[-1]["cy"]) == pytest.approx(2.2)


def test_visual_docx_keeps_page_raster_and_separates_editable_text(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"not parsed by mocked renderer")
    raster_bytes = b""
    commands = []

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        nonlocal raster_bytes
        commands.append(args)
        if args[0] == "pdftoppm":
            prefix = Path(args[-1])
            page_path = Path(f"{prefix}-1.png")
            Image.new("RGB", (600, 900), (234, 45, 67)).save(page_path, format="PNG")
            raster_bytes = page_path.read_bytes()
        return CompletedProcess(args=args, returncode=0, stdout="\f", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: fake_ocr_data())

    output = converter.pdf_to_visual_docx(source, tmp_path, dpi=300, language="eng")
    document = WordDocument(output)

    assert output.name == "scan-editable.docx"
    assert document.sections[0].page_width == 144 * 12700
    assert document.sections[0].page_height == 216 * 12700
    with ZipFile(output) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "wp:anchor" in xml
    assert all(word in xml for word in ("OCR", "transcript", "words"))
    assert "EditableOCR" in xml
    root = ET.fromstring(xml)
    ns = {"wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing", "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    anchor = root.find(".//wp:anchor", ns)
    assert anchor.find("wp:positionH/wp:posOffset", ns).text == "0"
    assert anchor.find("wp:positionV/wp:posOffset", ns).text == "0"
    assert anchor.find("wp:extent", ns).attrib == {"cx": "1828800", "cy": "2743200"}
    page_size = root.find(".//w:sectPr/w:pgSz", ns)
    assert page_size.attrib[f"{{{ns['w']}}}w"] == "2880"
    assert page_size.attrib[f"{{{ns['w']}}}h"] == "4320"
    assert raster_bytes
    assert len(document.part.package.image_parts) == 1
    embedded = Image.open(__import__("io").BytesIO(next(iter(document.part.package.image_parts)).blob))
    assert embedded.size == (600, 900)
    assert any(command[:3] == ["pdftoppm", "-r", "300"] and "-cropbox" not in command and "-png" in command for command in commands)

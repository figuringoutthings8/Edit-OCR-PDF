from pathlib import Path
from subprocess import CompletedProcess, run
import shutil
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


def test_visual_docx_preserves_native_docx_package_without_pdf_flattening(tmp_path, monkeypatch):
    source = tmp_path / "native.docx"
    source.write_bytes(b"original docx package")
    copied = tmp_path / "native-editable.docx"
    calls = []

    def copy_native(src, dst):
        calls.append((src, dst))
        Path(dst).write_bytes(Path(src).read_bytes())

    monkeypatch.setattr(converter.shutil, "copy2", copy_native)
    monkeypatch.setattr(converter, "office_convert", lambda *_args: pytest.fail("DOCX must not be flattened"))
    monkeypatch.setattr(converter, "pdf_to_visual_docx", lambda *_args: pytest.fail("OCR overlay must not run for native DOCX"))

    output, metadata = converter.convert(source, tmp_path, "visual-docx", 300, "eng", False)

    assert output == copied
    assert output.read_bytes() == source.read_bytes()
    assert metadata is None
    assert calls == [(source, copied)]


def test_page_artwork_preserves_logo_watermark_signature_and_reconstructs_header_body_footer_text(tmp_path, monkeypatch):
    raster = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((30, 20, 80, 40), fill="black")
    draw.rectangle((120, 10, 160, 30), fill=(30, 100, 190))  # logo artwork
    draw.rectangle((100, 35, 170, 50), fill="black")  # date just above body boundary
    draw.rectangle((30, 140, 60, 160), fill="black")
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

    assert [text for _, text, _ in lines] == ["LETTERHEAD", "12/01/2025", "BODYTEXT", "FOOTER"]
    assert min(cleaned.getpixel((40, 30))) > 150  # recognized letterhead text is editable
    assert cleaned.getpixel((130, 20)) == (30, 100, 190)  # logo artwork remains unchanged
    assert min(cleaned.getpixel((40, 280))) > 150  # recognized footer text is editable
    assert cleaned.getpixel((80, 150)) == (170, 170, 170)  # light watermark survives
    assert cleaned.getpixel((29, 150)) != (160, 160, 160)  # antialiased text fringe is cleaned
    assert cleaned.getpixel((27, 150)) == (170, 170, 170)  # nearby non-text detail is preserved
    assert cleaned.getpixel((110, 185)) == (0, 0, 0)  # handwritten signature remains unchanged
    assert min(cleaned.getpixel((45, 150))) > 150  # OCR body glyph is cleaned for editing
    assert min(cleaned.getpixel((110, 40))) > 150  # date above body is cleaned for editing


def test_colored_watermark_crossing_ocr_text_is_preserved(tmp_path, monkeypatch):
    raster = Image.new("RGB", (220, 180), "white")
    draw = ImageDraw.Draw(raster)
    # Simulate dark printed text with a pale orange watermark crossing through it.
    draw.rectangle((60, 70, 150, 100), fill=(20, 20, 20))
    draw.line((25, 125, 180, 45), fill=(232, 178, 132), width=7)
    page = tmp_path / "watermark-crossing-text.png"
    raster.save(page)
    data = {
        "text": ["BODYTEXT"], "conf": ["95"],
        "left": [55], "top": [65], "width": [105], "height": [40],
        "block_num": [1], "par_num": [1], "line_num": [1],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [text for _, text, _ in lines] == ["BODYTEXT"]
    # The pale orange watermark pixel lies inside the OCR box and must survive cleanup.
    assert cleaned.getpixel((110, 81)) == (232, 178, 132)
    # A dark text pixel away from the watermark should be removed for editable overlay.
    assert min(cleaned.getpixel((70, 80))) > 150


def test_textbox_respects_inferred_center_and_right_alignment():
    for alignment in ("center", "right"):
        document = WordDocument()
        paragraph = document.add_paragraph()
        visual_converter._add_textbox(
            paragraph, 1, (100, 100, 300, 125), "Aligned text",
            600, 800, 600, 800, "202020", alignment,
        )
        assert f'<w:jc w:val="{alignment}"/>' in paragraph._p.xml


def test_uppercase_ocr_text_does_not_gain_invented_bold_or_underline():
    document = WordDocument()
    paragraph = document.add_paragraph()
    visual_converter._add_textbox(
        paragraph, 1, (100, 100, 300, 125), "CERTIFICATE OF EMPLOYMENT",
        600, 800, 600, 800, "202020",
    )
    xml = paragraph._p.xml
    assert "<w:b" not in xml
    assert "<w:u" not in xml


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
def test_visual_docx_preserves_native_docx_or_normalizes_other_inputs_before_ocr(tmp_path, monkeypatch, source_name, adapter):
    source = tmp_path / source_name
    source.write_bytes(b"sample input")
    normalized_pdf = tmp_path / "normalized.pdf"
    output = tmp_path / ("letter-editable.docx" if source.suffix.lower() == ".docx" else "result.docx")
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
    if adapter == "office" and source.suffix.lower() == ".docx":
        assert calls == []  # Native DOCX package preservation bypasses LibreOffice.
    elif adapter:
        assert calls and calls[0][0] == adapter
    else:
        assert calls == []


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
    assert "OCR transcript words" in xml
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



def test_visual_regression_round_trip_preserves_page_artwork(tmp_path, monkeypatch):
    if not shutil.which("soffice"):
        pytest.skip("LibreOffice is required for the DOCX visual round-trip test.")
    import fitz

    source = tmp_path / "artwork.pdf"
    page = tmp_path / "artwork.png"
    # Deterministic artwork fixture: border, colored logo, diagonal watermark, and signature-like mark.
    artwork = Image.new("RGB", (300, 400), "white")
    draw = ImageDraw.Draw(artwork)
    draw.rectangle((8, 8, 291, 391), outline=(35, 55, 75), width=3)
    draw.rectangle((24, 22, 96, 58), fill=(35, 110, 175))
    draw.line((30, 310, 270, 90), fill=(232, 178, 132), width=5)
    draw.line([(180, 330), (194, 316), (207, 335), (223, 315), (240, 330)], fill=(20, 20, 20), width=2)
    artwork.save(page)
    source.write_bytes(b"synthetic visual regression source")
    monkeypatch.setattr(
        visual_converter, "_clean_and_ocr_page",
        lambda path, *_args: (Image.open(path).convert("RGB"), []),
    )

    docx_path = visual_converter.pdf_to_faithful_docx(
        source, [page], tmp_path, 72, "eng", page_sizes_pt=[(300.0, 400.0)]
    )
    profile = tmp_path / "lo-visual-profile"
    rendered = run(
        ["soffice", "--headless", "--nologo", "--nodefault", "--nolockcheck",
         f"-env:UserInstallation={profile.resolve().as_uri()}", "--convert-to", "pdf",
         "--outdir", str(tmp_path), str(docx_path)],
        cwd=tmp_path, capture_output=True, text=True, timeout=90, check=False,
    )
    assert rendered.returncode == 0, rendered.stderr or rendered.stdout
    output_pdf = tmp_path / f"{docx_path.stem}.pdf"
    assert output_pdf.is_file()
    with fitz.open(output_pdf) as pdf:
        assert pdf.page_count == 1
        actual = Image.frombytes("RGB", (300, 400), pdf[0].get_pixmap(matrix=fitz.Matrix(1, 1), alpha=False).samples)
    expected = Image.open(page).convert("RGB")
    import numpy as np
    difference = np.abs(np.asarray(actual, dtype=np.int16) - np.asarray(expected, dtype=np.int16))
    # Font-engine and page-raster rounding can vary slightly; geometry/artwork loss cannot.
    assert float(difference.mean()) <= 2.0
    assert int(np.percentile(difference, 99)) <= 16

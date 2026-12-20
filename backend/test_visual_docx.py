from pathlib import Path
from subprocess import CompletedProcess
from zipfile import ZipFile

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


def test_page_artwork_preserves_letterhead_watermark_and_footer_while_cleaning_body_text(tmp_path, monkeypatch):
    raster = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(raster)
    draw.rectangle((30, 20, 80, 40), fill="black")
    draw.rectangle((30, 140, 60, 160), fill="black")
    draw.rectangle((70, 140, 95, 160), fill=(170, 170, 170))
    draw.rectangle((30, 270, 80, 290), fill="black")
    page = tmp_path / "features.png"
    raster.save(page)
    data = {
        "text": ["LETTERHEAD", "BODYTEXT", "FOOTER"],
        "conf": ["95", "95", "95"],
        "left": [30, 30, 30], "top": [20, 140, 270],
        "width": [50, 65, 50], "height": [20, 20, 20],
        "block_num": [1, 1, 1], "par_num": [1, 1, 1], "line_num": [1, 2, 3],
    }
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_args, **_kwargs: data)

    cleaned, lines = visual_converter._clean_and_ocr_page(page, "eng", 300)

    assert [text for _, text, _ in lines] == ["BODYTEXT"]
    assert cleaned.getpixel((40, 30)) == (0, 0, 0)  # letterhead remains unchanged
    assert cleaned.getpixel((40, 280)) == (0, 0, 0)  # footer remains unchanged
    assert cleaned.getpixel((80, 150)) == (170, 170, 170)  # light watermark survives
    assert min(cleaned.getpixel((45, 150))) > 150  # OCR body glyph is cleaned for editing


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
    assert raster_bytes
    assert len(document.part.package.image_parts) == 1
    embedded = Image.open(__import__("io").BytesIO(next(iter(document.part.package.image_parts)).blob))
    assert embedded.size == (600, 900)
    assert any(command[:3] == ["pdftoppm", "-r", "300"] and "-png" in command for command in commands)

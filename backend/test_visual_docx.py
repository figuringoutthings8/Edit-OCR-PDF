from pathlib import Path
from subprocess import CompletedProcess
from zipfile import ZipFile

from docx import Document as WordDocument
from PIL import Image

import app as converter


def fake_ocr_data(text="OCR transcript words"):
    words = text.split()
    return {
        "text": words, "conf": ["95"] * len(words),
        "left": [100 + i * 80 for i in range(len(words))], "top": [250] * len(words),
        "width": [70] * len(words), "height": [24] * len(words),
        "block_num": [1] * len(words), "par_num": [1] * len(words), "line_num": [1] * len(words),
    }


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

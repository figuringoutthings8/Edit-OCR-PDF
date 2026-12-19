from pathlib import Path
from subprocess import CompletedProcess

from docx import Document as WordDocument
from PIL import Image

import app as converter


def test_visual_docx_keeps_page_raster_and_separates_editable_text(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"not parsed by mocked renderer")
    raster_bytes = b""

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        nonlocal raster_bytes
        if args[0] == "pdftoppm":
            prefix = Path(args[-1])
            page_path = Path(f"{prefix}-1.png")
            Image.new("RGB", (600, 900), (234, 45, 67)).save(page_path, format="PNG")
            raster_bytes = page_path.read_bytes()
        return CompletedProcess(args=args, returncode=0, stdout="\f", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    monkeypatch.setattr(converter.pytesseract, "image_to_string", lambda *_args, **_kwargs: "OCR transcript words")

    output = converter.pdf_to_visual_docx(source, tmp_path, dpi=300, language="eng")
    document = WordDocument(output)

    assert output.name == "scan-visual-copy.docx"
    assert len(document.inline_shapes) == 1
    assert document.sections[0].page_width == document.inline_shapes[0].width
    assert document.sections[0].page_height == document.inline_shapes[0].height
    visible_text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "Editable OCR transcript" in visible_text
    assert "OCR transcript words" in visible_text
    assert raster_bytes
    assert any(part.blob == raster_bytes for part in document.part.package.image_parts)

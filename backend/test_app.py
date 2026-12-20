from io import BytesIO
from pathlib import Path
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image as PILImage
import pymupdf

import app as converter

client = TestClient(converter.app)


def fake_ocr_data(text):
    words = text.split()
    return {
        "text": words, "conf": ["95"] * len(words),
        "left": [3 + i * 10 for i in range(len(words))], "top": [20] * len(words),
        "width": [9] * len(words), "height": [8] * len(words),
        "block_num": [1] * len(words), "par_num": [1] * len(words), "line_num": [1] * len(words),
    }


def test_ocrmypdf_pdf_check_works_with_current_pikepdf_api(tmp_path):
    from ocrmypdf.helpers import check_pdf

    source = tmp_path / "basic.pdf"
    pdf = converter.canvas.Canvas(str(source))
    pdf.drawString(40, 750, "OCR compatibility check")
    pdf.save()

    assert check_pdf(source) is True


def test_pdf_page_sizes_use_full_mediabox_and_rotation_to_keep_edge_padding(tmp_path):
    source = tmp_path / "source.pdf"
    pdf = converter.canvas.Canvas(str(source), pagesize=(600, 800))
    pdf.drawString(40, 760, "Visible page")
    pdf.save()
    cropped = tmp_path / "cropped.pdf"
    from pikepdf import Array, open as open_pdf
    with open_pdf(source) as document:
        document.pages[0].obj["/CropBox"] = Array([20, 30, 580, 770])
        document.pages[0].obj["/Rotate"] = 90
        document.save(cropped)

    assert converter.get_pdf_page_sizes_pt(cropped) == [(800.0, 600.0)]


def test_pdf_page_sizes_resolve_inherited_rotation_and_user_unit(tmp_path):
    from pikepdf import Array, open as open_pdf

    source = tmp_path / "inherited-page-geometry.pdf"
    pdf = converter.canvas.Canvas(str(source), pagesize=(600, 800))
    pdf.drawString(40, 760, "Inherited page geometry")
    pdf.save()
    inherited = tmp_path / "inherited-page-geometry-saved.pdf"
    with open_pdf(source) as document:
        page = document.pages[0]
        parent = page.obj.Parent
        parent["/MediaBox"] = Array([-10, -20, 590, 780])
        parent["/Rotate"] = 270
        del page.obj["/MediaBox"]
        del page.obj["/Rotate"]
        page.obj["/UserUnit"] = 2
        document.save(inherited)

    assert converter.get_pdf_page_sizes_pt(inherited) == [(1600.0, 1200.0)]


def test_rendered_page_sort_is_numeric_not_lexical(tmp_path):
    paths = [tmp_path / f"scan-page-{number}.png" for number in (1, 10, 2)]
    assert sorted(paths, key=converter.rendered_page_sort_key) == [
        tmp_path / "scan-page-1.png", tmp_path / "scan-page-2.png", tmp_path / "scan-page-10.png"
    ]


def test_chunked_conversion_upload_is_bounded_before_multipart_parse(monkeypatch):
    monkeypatch.setattr(converter, "MAX_UPLOAD_BYTES", 64)
    monkeypatch.setattr(converter, "MAX_UPLOAD_MB", 1)

    boundary = b"security-audit"
    body = (
        b"--" + boundary + b"\r\nContent-Disposition: form-data; name=\"file\"; filename=\"large.pdf\"\r\n"
        b"Content-Type: application/pdf\r\n\r\n" + b"x" * (1200 * 1024) + b"\r\n--" + boundary + b"--\r\n"
    )

    def chunks():
        yield body[:600 * 1024]
        yield body[600 * 1024:]

    response = client.post(
        "/api/convert",
        content=chunks(),
        headers={"Content-Type": "multipart/form-data; boundary=security-audit"},
    )

    assert response.status_code == 413
    assert response.json()["detail"] == "Request exceeds the 1 MB upload limit."


def test_cors_rejects_unlisted_browser_origins():
    response = client.get("/api/health", headers={"Origin": "https://untrusted.example"})

    assert "access-control-allow-origin" not in response.headers


def test_health_reports_server_software():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["service"] == "Paperflow Self-Hosted Converter"
    assert "soffice" in response.json()["engines"]


def test_txt_to_pdf_is_generated_by_local_engine():
    response = client.post(
        "/api/convert",
        files={"file": ("notes.txt", b"local conversion works", "text/plain")},
        data={"target": "pdf"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-")
    assert response.headers["x-conversion-engine"] == "Paperflow-self-hosted"


def test_image_is_embedded_into_pdf_without_external_api():
    buffer = BytesIO()
    PILImage.new("RGB", (16, 16), (255, 0, 0)).save(buffer, format="PNG")
    response = client.post(
        "/api/convert",
        files={"file": ("pixel.png", buffer.getvalue(), "image/png")},
        data={"target": "pdf"},
    )
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")


def test_conversion_job_files_are_removed_after_download_and_response_is_not_cached(monkeypatch, tmp_path):
    job_dir = tmp_path / "paperflow-private-job"
    job_dir.mkdir()
    monkeypatch.setattr(converter.tempfile, "mkdtemp", lambda prefix: str(job_dir))
    buffer = BytesIO()
    PILImage.new("RGB", (16, 16), (255, 0, 0)).save(buffer, format="PNG")

    response = client.post(
        "/api/convert",
        files={"file": ("private-scan.png", buffer.getvalue(), "image/png")},
        data={"target": "pdf"},
    )

    assert response.status_code == 200
    assert response.content.startswith(b"%PDF-")
    assert response.headers["cache-control"] == "no-store, private, max-age=0"
    assert response.headers["pragma"] == "no-cache"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert not job_dir.exists()


def test_failed_conversion_removes_temp_files_without_logging_filename(monkeypatch, tmp_path, capsys):
    job_dir = tmp_path / "paperflow-failed-job"
    job_dir.mkdir()
    monkeypatch.setattr(converter.tempfile, "mkdtemp", lambda prefix: str(job_dir))

    def fail_conversion(*args, **kwargs):
        raise RuntimeError("synthetic conversion failure")

    monkeypatch.setattr(converter, "convert", fail_conversion)
    response = client.post(
        "/api/convert",
        files={"file": ("private-name.txt", b"sensitive text", "text/plain")},
        data={"target": "pdf"},
    )

    assert response.status_code == 500
    assert "Temporary job files were removed" in response.json()["detail"]
    assert not job_dir.exists()
    assert "private-name.txt" not in capsys.readouterr().out


def test_images_to_pdf_merges_each_page_in_selected_order(monkeypatch, tmp_path):
    sources = [tmp_path / "001-front.png", tmp_path / "002-back.png"]
    for source in sources:
        source.write_bytes(b"image")

    def fake_image_to_pdf(source, out_dir):
        page_pdf = out_dir / f"{source.stem}.pdf"
        page_pdf.write_bytes(source.stem.encode())
        return page_pdf

    command_args = []

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        command_args.extend(args)
        Path(args[-1]).write_bytes(b"joined")
        from subprocess import CompletedProcess
        return CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(converter, "image_to_pdf", fake_image_to_pdf)
    monkeypatch.setattr(converter, "run_command", fake_command)
    output = converter.images_to_pdf(sources, tmp_path)
    assert output.name == "front-combined.pdf"
    assert output.read_bytes() == b"joined"
    assert command_args[0] == "pdfunite"
    assert command_args[1:3] == [str(tmp_path / "001-front.pdf"), str(tmp_path / "002-back.pdf")]


def test_multiple_scans_combine_into_one_pdf_in_selected_order(monkeypatch):
    page1 = BytesIO()
    page2 = BytesIO()
    PILImage.new("RGB", (16, 16), (255, 0, 0)).save(page1, format="PNG")
    PILImage.new("RGB", (16, 16), (0, 0, 255)).save(page2, format="PNG")
    observed = []

    def fake_images_to_pdf(sources, out_dir):
        observed.extend(source.name for source in sources)
        output = out_dir / "combined.pdf"
        output.write_bytes(b"%PDF-combined")
        return output

    monkeypatch.setattr(converter, "images_to_pdf", fake_images_to_pdf)
    response = client.post(
        "/api/convert",
        files=[
            ("files", ("first.png", page1.getvalue(), "image/png")),
            ("files", ("second.png", page2.getvalue(), "image/png")),
        ],
        data={"target": "pdf"},
    )
    assert response.status_code == 200
    assert response.content == b"%PDF-combined"
    assert observed == ["001-first.png", "002-second.png"]


def test_scan_without_dpi_metadata_gets_printable_300dpi_page_without_resampling(monkeypatch, tmp_path):
    source = tmp_path / "scan.png"
    PILImage.new("RGB", (300, 600), (255, 0, 0)).save(source, format="PNG")
    captured = {}

    def fake_img2pdf(*images, **kwargs):
        captured.update(kwargs)
        return b"lossless-pdf-wrapper"

    monkeypatch.setattr(converter.img2pdf, "convert", fake_img2pdf)
    output = converter.image_to_pdf(source, tmp_path)
    layout = captured["layout_fun"](300, 600, (96, 96))
    assert output.read_bytes() == b"lossless-pdf-wrapper"
    assert layout == (72, 144, 72, 144)


def test_rejects_unsupported_target():
    response = client.post(
        "/api/convert",
        files={"file": ("notes.txt", b"hi", "text/plain")},
        data={"target": "exe"},
    )
    assert response.status_code == 422


def test_rejects_unsupported_input_extension():
    response = client.post(
        "/api/convert",
        files={"file": ("program.exe", b"no", "application/octet-stream")},
        data={"target": "pdf"},
    )
    assert response.status_code == 415


def test_searchable_pdf_keeps_artwork_unrotated_and_unoptimized(monkeypatch, tmp_path):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"source pdf")
    commands = []
    monkeypatch.setattr(converter, "get_pdf_page_count", lambda *_: 1)

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        commands.append(args)
        Path(args[-1]).write_bytes(b"searchable pdf")
        from subprocess import CompletedProcess
        return CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    output, _ = converter.convert(source, tmp_path, "searchable-pdf", 200, "eng", False)
    args = commands[0]
    assert output.read_bytes() == b"searchable pdf"
    assert "--redo-ocr" in args and "--optimize" in args and "0" in args
    assert "--output-type" in args and args[args.index("--output-type") + 1] == "pdf"
    assert "--deskew" not in args and "--rotate-pages" not in args


def test_pdf_text_ocr_fallback_uses_ghostscript_safe_output_type(monkeypatch, tmp_path):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"source pdf")
    commands = []
    monkeypatch.setattr(converter, "get_pdf_page_count", lambda *_: 1)

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        commands.append(args)
        if args[0] == "pdftotext":
            destination = Path(args[-1])
            destination.write_text("Recognized text" if "-ocr.pdf" in args[-2] else "", encoding="utf-8")
        elif args[0] == "ocrmypdf":
            Path(args[-1]).write_bytes(b"searchable pdf")
        from subprocess import CompletedProcess
        return CompletedProcess(args=args, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    output, _ = converter.convert(source, tmp_path, "txt", 200, "eng", True)

    ocr_args = next(args for args in commands if args[0] == "ocrmypdf")
    assert "--skip-text" in ocr_args
    assert "--output-type" in ocr_args and ocr_args[ocr_args.index("--output-type") + 1] == "pdf"
    assert output.read_text(encoding="utf-8") == "Recognized text"


def test_declared_oversized_request_is_rejected_before_multipart_parsing(monkeypatch):
    monkeypatch.setattr(converter, "MAX_UPLOAD_BYTES", 100)
    monkeypatch.setattr(converter, "MAX_UPLOAD_MB", 1)
    response = client.post(
        "/api/convert",
        files={"file": ("notes.txt", b"x" * (1024 * 1024 + 100), "text/plain")},
        data={"target": "pdf"},
    )
    assert response.status_code == 413


def test_visual_docx_dpi_uses_configured_render_limit(monkeypatch):
    monkeypatch.setattr(converter, "VISUAL_DOCX_DPI", 150)
    response = client.post(
        "/api/convert",
        files={"file": ("scan.pdf", b"not parsed after dpi validation", "application/pdf")},
        data={"target": "visual-docx", "dpi": "200", "language": "eng"},
    )
    assert response.status_code == 422
    assert "limited to 150 DPI" in response.json()["detail"]


def test_image_pixel_limit_rejects_oversized_dimensions(monkeypatch, tmp_path):
    monkeypatch.setattr(converter, "MAX_IMAGE_PIXELS", 100)
    image_path = tmp_path / "large.png"
    PILImage.new("RGB", (11, 10)).save(image_path)
    with pytest.raises(converter.ConversionError, match="pixel safety limit"):
        converter.validate_image_size(image_path)


def test_office_archive_rejects_expansion_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(converter, "MAX_OFFICE_UNPACKED_MB", 10)
    document_path = tmp_path / "large.docx"
    with zipfile.ZipFile(document_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"a" * (11 * 1024 * 1024))
    with pytest.raises(converter.ConversionError, match="expands beyond"):
        converter.validate_office_archive(document_path)


def test_scanned_pdf_to_docx_falls_back_to_page_ocr(monkeypatch, tmp_path):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"scanned pdf")
    calls = []

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        calls.append(args)
        if args[0] == "pdftotext":
            return __import__("subprocess").CompletedProcess(args, 0, stdout="", stderr="")
        if args[0] == "pdftoppm":
            rendered = Path(f"{args[-1]}-1.png")
            PILImage.new("RGB", (40, 60), "white").save(rendered)
        return __import__("subprocess").CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_a, **_k: fake_ocr_data("recognized scan text"))
    output, used_ocr = converter.pdf_to_editable_docx(source, tmp_path, 200, "eng")
    assert used_ocr is True
    with zipfile.ZipFile(output) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "recognized scan text" in xml
    assert "EditableOCR" in xml
    assert any(args[0] == "pdftoppm" and "-png" in args for args in calls)


def test_hidden_ocr_layer_does_not_suppress_ocr_when_pdf2docx_returns_image_only(monkeypatch, tmp_path):
    source = tmp_path / "hidden-ocr.pdf"
    source.write_bytes(b"pdf with invisible OCR")
    calls = []

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        calls.append(args)
        if args[0] == "pdftotext":
            return __import__("subprocess").CompletedProcess(args, 0, stdout="hidden OCR text that pdf2docx cannot see", stderr="")
        if args[0] == "pdf2docx":
            __import__("docx").Document().save(args[-1])
        elif args[0] == "pdftoppm":
            PILImage.new("RGB", (40, 60), "white").save(f"{args[-1]}-1.png")
        return __import__("subprocess").CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_a, **_k: fake_ocr_data("actual visible words"))
    output, used_ocr = converter.pdf_to_editable_docx(source, tmp_path, 200, "eng")
    assert used_ocr is True
    with zipfile.ZipFile(output) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "actual visible words" in xml
    assert any(args[0] == "pdf2docx" for args in calls)
    assert any(args[0] == "pdftoppm" for args in calls)


def test_text_pdf_to_docx_uses_native_pdf_reconstruction(monkeypatch, tmp_path):
    source = tmp_path / "text.pdf"
    source.write_bytes(b"text pdf")
    calls = []

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        calls.append(args)
        if args[0] == "pdftotext":
            return __import__("subprocess").CompletedProcess(args, 0, stdout="This PDF contains enough selectable text for normal layout reconstruction.", stderr="")
        word = __import__("docx").Document()
        word.add_paragraph("Reconstructed visible text")
        word.save(args[-1])
        return __import__("subprocess").CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(converter, "run_command", fake_command)
    output, used_ocr = converter.pdf_to_editable_docx(source, tmp_path, 200, "eng")
    assert used_ocr is False
    assert "Reconstructed visible text" in "\n".join(p.text for p in __import__("docx").Document(output).paragraphs)
    assert any(args[0] == "pdf2docx" for args in calls)


def test_pdf_page_limit_is_checked_before_conversion(monkeypatch, tmp_path):
    source = tmp_path / "many.pdf"
    source.write_bytes(b"fake pdf")
    monkeypatch.setattr(converter, "MAX_PDF_PAGES", 2)
    monkeypatch.setattr(converter, "get_pdf_page_count", lambda *_: 3)
    with pytest.raises(converter.ConversionError, match="limits PDFs to 2 pages"):
        converter.convert(source, tmp_path, "txt", 200, "eng", False)


def test_visual_docx_api_runs_ocr_and_returns_positioned_editable_text(monkeypatch):
    from subprocess import CompletedProcess
    from zipfile import ZipFile

    def fake_command(args, *, cwd, timeout=converter.JOB_TIMEOUT_SECONDS):
        if args[0] == "pdfinfo":
            return CompletedProcess(args, 0, stdout="Pages: 1\n", stderr="")
        if args[0] == "pdftoppm":
            page_path = Path(f"{args[-1]}-1.png")
            image = PILImage.new("RGB", (300, 420), "white")
            image.save(page_path)
            return CompletedProcess(args, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected engine call: {args[0]}")

    monkeypatch.setattr(converter, "run_command", fake_command)
    body_words = fake_ocr_data("editable backend words")
    body_words["top"] = [120] * len(body_words["text"])
    monkeypatch.setattr(converter.pytesseract, "image_to_data", lambda *_a, **_k: body_words)
    response = client.post(
        "/api/convert",
        files={"file": ("scan.pdf", b"mock PDF bytes", "application/pdf")},
        data={"target": "visual-docx", "dpi": "200", "language": "eng"},
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    with ZipFile(BytesIO(response.content)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "wp:anchor" in xml
    assert "EditableOCR" in xml
    assert "editable backend words" in xml


def test_api_key_is_enforced_when_configured(monkeypatch):
    monkeypatch.setattr(converter, "API_KEY", "test-key")
    response = client.post(
        "/api/convert",
        files={"file": ("notes.txt", b"hi", "text/plain")},
        data={"target": "pdf"},
    )
    assert response.status_code == 401
    response = client.post(
        "/api/convert",
        files={"file": ("notes.txt", b"hi", "text/plain")},
        data={"target": "pdf"},
        headers={"X-API-Key": "test-key"},
    )
    assert response.status_code == 200



@pytest.mark.parametrize("extension", ["pptx", "xlsx", "ods", "ppt"])
def test_native_office_preservation_copies_package_without_conversion(tmp_path, monkeypatch, extension):
    source = tmp_path / f"original.{extension}"
    # A package-like byte stream is sufficient: this path must not inspect or rewrite it.
    original = b"PK\x03\x04 native Office package fixture\x00with embedded structure"
    source.write_bytes(original)
    monkeypatch.setattr(converter, "office_convert", lambda *_args: pytest.fail("Native preservation must not invoke LibreOffice"))
    output, metadata = converter.convert(source, tmp_path, "native", 300, "eng", False)
    assert output.name == f"original-preserved.{extension}"
    assert output.read_bytes() == original
    assert metadata is None



def test_pdf_page_size_reader_applies_each_page_rotation(tmp_path):
    pdf = pymupdf.open()
    first = pdf.new_page(width=300, height=500)
    first.set_rotation(90)
    pdf.new_page(width=612, height=792)
    path = tmp_path / "rotated-mixed-pages.pdf"
    pdf.save(path)
    pdf.close()
    assert converter.get_pdf_page_sizes_pt(path) == [(500.0, 300.0), (612.0, 792.0)]

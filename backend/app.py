from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Literal

import img2pdf
import pytesseract
from docx import Document as WordDocument
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.shared import Inches, Pt
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from PIL import Image as PILImage
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from starlette.background import BackgroundTask

APP_NAME = "Paperflow Self-Hosted Converter"
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "100"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
JOB_TIMEOUT_SECONDS = int(os.getenv("JOB_TIMEOUT_SECONDS", "180"))
OCR_LANGUAGES = os.getenv("OCR_LANGUAGES", "eng")
API_KEY = os.getenv("PAPERFLOW_API_KEY", "").strip()
CORS_ORIGINS = [x.strip() for x in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if x.strip()]
ALLOWED_INPUTS = {"pdf", "doc", "docx", "odt", "rtf", "txt", "md", "ppt", "pptx", "odp", "xls", "xlsx", "ods", "csv", "png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp"}
ALLOWED_TARGETS = {"pdf", "docx", "txt", "jpg", "png", "searchable-pdf", "visual-docx"}
OFFICE_EXTENSIONS = {"doc", "docx", "odt", "rtf", "ppt", "pptx", "odp", "xls", "xlsx", "ods", "csv"}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp"}

app = FastAPI(title=APP_NAME, version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key"],
    expose_headers=["Content-Disposition", "X-Conversion-Engine"],
)
job_slots = asyncio.Semaphore(max(1, int(os.getenv("MAX_CONCURRENT_JOBS", "2"))))


class ConversionError(Exception):
    """An expected, user-correctable conversion failure."""


def verify_api_key(provided: str | None) -> None:
    # No key is suitable only for loopback/private-network development.
    if API_KEY and provided != API_KEY:
        raise HTTPException(status_code=401, detail="A valid self-hosted API key is required.")


def run_command(args: list[str], *, cwd: Path, timeout: int = JOB_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise ConversionError(f"Required local engine is missing: {args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ConversionError(f"Conversion exceeded the {timeout}-second server limit.") from exc
    if result.returncode != 0:
        reason = (result.stderr or result.stdout or "Conversion engine failed.").strip().splitlines()[-1]
        raise ConversionError(reason[:400])
    return result


def office_convert(source: Path, out_dir: Path, target: str) -> Path:
    profile = out_dir / "lo-profile"
    profile_uri = profile.resolve().as_uri()
    target_arg = "pdf" if target == "searchable-pdf" else target
    run_command([
        "soffice", "--headless", "--nologo", "--nodefault", "--nolockcheck",
        f"-env:UserInstallation={profile_uri}", "--convert-to", target_arg,
        "--outdir", str(out_dir), str(source),
    ], cwd=out_dir)
    output = out_dir / f"{source.stem}.{target_arg}"
    if not output.is_file() or output.stat().st_size == 0:
        raise ConversionError("The office engine did not produce an output file. Check the input format and installed fonts.")
    return output


def image_to_pdf(source: Path, out_dir: Path) -> Path:
    output = out_dir / f"{source.stem}.pdf"
    if source.suffix.lower() in {".jpg", ".jpeg", ".png", ".tif", ".tiff"}:
        try:
            output.write_bytes(img2pdf.convert(str(source)))
            return output
        except Exception:
            # Pillow normalization below handles decoder-supported nonstandard images.
            pass
    try:
        with PILImage.open(source) as image:
            frames = []
            for frame in range(getattr(image, "n_frames", 1)):
                image.seek(frame)
                frames.append(image.convert("RGB"))
            if not frames:
                raise ConversionError("No image frames were found.")
            frames[0].save(output, "PDF", save_all=True, append_images=frames[1:])
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError("This image could not be decoded by the local image engine.") from exc
    return output


def text_to_pdf(source: Path, out_dir: Path) -> Path:
    output = out_dir / f"{source.stem}.pdf"
    try:
        text = source.read_text(encoding="utf-8-sig", errors="replace")
        pdf = canvas.Canvas(str(output), pagesize=A4, pageCompression=1)
        width, height = A4
        font_name, font_size = "Helvetica", 10
        margin_x, top = 42, height - 48
        y = top
        pdf.setFont(font_name, font_size)
        for line in text.splitlines() or [""]:
            line = line.expandtabs(4)
            # Wrap long text without clipping at the right page edge.
            while line:
                part, line = line[:100], line[100:]
                if y < 42:
                    pdf.showPage(); pdf.setFont(font_name, font_size); y = top
                pdf.drawString(margin_x, y, line_safe(part))
                y -= 14
        pdf.save()
    except Exception as exc:
        raise ConversionError("Could not lay out the text file as a PDF.") from exc
    return output


def line_safe(text: str) -> str:
    # ReportLab's built-in Helvetica is WinAnsi. Use replacement rather than failing on Unicode.
    return text.encode("cp1252", errors="replace").decode("cp1252")


def ocr_image(source: Path, out_dir: Path, target: str, language: str) -> Path:
    try:
        text = pytesseract.image_to_string(str(source), lang=language, timeout=JOB_TIMEOUT_SECONDS)
    except pytesseract.TesseractNotFoundError as exc:
        raise ConversionError("Tesseract OCR is not installed in the server image.") from exc
    except pytesseract.TesseractError as exc:
        raise ConversionError("OCR failed. Verify the requested language models are installed.") from exc
    if target == "txt":
        output = out_dir / f"{source.stem}.txt"
        output.write_text(text, encoding="utf-8")
        return output
    if target == "docx":
        output = out_dir / f"{source.stem}.docx"
        document = WordDocument()
        for line in text.splitlines():
            document.add_paragraph(line)
        document.save(output)
        return output
    if target == "pdf":
        text_file = out_dir / f"{source.stem}.txt"
        text_file.write_text(text, encoding="utf-8")
        return text_to_pdf(text_file, out_dir)
    raise ConversionError("Image OCR supports TXT, DOCX, or PDF output.")


def pdf_to_visual_docx(source: Path, out_dir: Path, dpi: int, language: str) -> Path:
    """Create a visual-first Word file: lossless full-page renders plus a separate editable OCR transcript."""
    prefix = out_dir / f"{source.stem}-visual-page"
    run_command(["pdftoppm", "-r", str(dpi), "-png", str(source), str(prefix)], cwd=out_dir)
    pages = sorted(out_dir.glob(f"{prefix.name}-*.png"))
    if not pages:
        raise ConversionError("PDF renderer produced no pages for the visual Word export.")

    extracted = run_command(["pdftotext", "-layout", str(source), "-"], cwd=out_dir).stdout
    page_texts = extracted.split("\f")
    if page_texts and not page_texts[-1].strip():
        page_texts.pop()
    while len(page_texts) < len(pages):
        page_texts.append("")

    document = WordDocument()
    document.core_properties.title = f"{source.stem} — visual copy with editable transcript"
    normal = document.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10)
    for index, image_path in enumerate(pages):
        if index == 0:
            section = document.sections[0]
        else:
            section = document.add_section(WD_SECTION.NEW_PAGE)
        with PILImage.open(image_path) as image:
            px_width, px_height = image.size
        page_width, page_height = Inches(px_width / dpi), Inches(px_height / dpi)
        section.page_width = page_width
        section.page_height = page_height
        section.top_margin = section.bottom_margin = Inches(0)
        section.left_margin = section.right_margin = Inches(0)
        section.header_distance = section.footer_distance = Inches(0)

        paragraph = document.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.space_before = Pt(0)
        paragraph.paragraph_format.space_after = Pt(0)
        paragraph.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
        paragraph.paragraph_format.line_spacing = page_height
        paragraph.add_run().add_picture(str(image_path), width=page_width, height=page_height)

        if not page_texts[index].strip():
            try:
                page_texts[index] = pytesseract.image_to_string(str(image_path), lang=language, timeout=JOB_TIMEOUT_SECONDS)
            except pytesseract.TesseractError as exc:
                raise ConversionError("OCR for the editable transcript failed; check that the selected language model is installed.") from exc

    # Editable OCR is kept after the visual pages so text edits cannot move or repaint the preserved artwork.
    transcript = document.add_section(WD_SECTION.NEW_PAGE)
    transcript.page_width, transcript.page_height = Inches(8.27), Inches(11.69)
    transcript.top_margin = transcript.bottom_margin = Inches(0.7)
    transcript.left_margin = transcript.right_margin = Inches(0.75)
    transcript.header_distance = transcript.footer_distance = Inches(0.3)
    document.add_heading("Editable OCR transcript", level=1)
    document.add_paragraph("The preceding pages are lossless image renders of the source PDF. This separately editable transcript is provided so edits do not disturb the visual copy.")
    for index, text in enumerate(page_texts, start=1):
        document.add_heading(f"Page {index}", level=2)
        document.add_paragraph(text.strip() or "[No text could be recognized on this page.]")

    output = out_dir / f"{source.stem}-visual-copy.docx"
    document.save(output)
    return output


def render_pdf(source: Path, out_dir: Path, target: str, dpi: int) -> Path:
    prefix = out_dir / f"{source.stem}-page"
    fmt = "jpeg" if target == "jpg" else "png"
    args = ["pdftoppm", "-r", str(dpi), f"-{fmt}"]
    if target == "jpg":
        args += ["-jpegopt", "quality=95"]
    args += [str(source), str(prefix)]
    run_command(args, cwd=out_dir)
    pages = sorted(out_dir.glob(f"{prefix.name}-*.{fmt}"))
    if not pages:
        raise ConversionError("PDF renderer produced no pages.")
    if len(pages) == 1:
        destination = out_dir / f"{source.stem}.{fmt}"
        pages[0].replace(destination)
        return destination
    archive = out_dir / f"{source.stem}-{fmt}-pages.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for page in pages:
            zf.write(page, arcname=page.name)
    return archive


def convert(source: Path, out_dir: Path, target: str, dpi: int, language: str, use_ocr: bool) -> tuple[Path, str | None]:
    suffix = source.suffix.lower().lstrip(".")
    ocr_text: str | None = None
    if suffix == target:
        return source, None
    if target == "searchable-pdf":
        if suffix != "pdf":
            raise ConversionError("Searchable PDF output requires a PDF input.")
        output = out_dir / f"{source.stem}-searchable.pdf"
        run_command(["ocrmypdf", "--skip-text", "--rotate-pages", "--deskew", "--output-type", "pdf", "-l", language, str(source), str(output)], cwd=out_dir)
        if not output.is_file() or output.stat().st_size == 0:
            raise ConversionError("OCR did not produce a searchable PDF.")
        return output, None

    if suffix == "pdf" and target == "visual-docx":
        return pdf_to_visual_docx(source, out_dir, dpi, language), None

    if target in {"jpg", "png"} and suffix == "pdf":
        return render_pdf(source, out_dir, target, dpi), None

    if suffix == "pdf" and target == "txt":
        output = out_dir / f"{source.stem}.txt"
        run_command(["pdftotext", "-layout", str(source), str(output)], cwd=out_dir)
        if use_ocr and not output.read_text(encoding="utf-8", errors="replace").strip():
            searchable = out_dir / f"{source.stem}-ocr.pdf"
            run_command(["ocrmypdf", "--skip-text", "-l", language, str(source), str(searchable)], cwd=out_dir)
            run_command(["pdftotext", "-layout", str(searchable), str(output)], cwd=out_dir)
        return output, None

    if suffix in IMAGE_EXTENSIONS and target in {"txt", "docx"}:
        return ocr_image(source, out_dir, target, language), None

    if suffix in IMAGE_EXTENSIONS and target == "pdf":
        return image_to_pdf(source, out_dir), None

    if suffix in {"txt", "md"} and target == "pdf":
        return text_to_pdf(source, out_dir), None

    if suffix == "pdf" and target == "docx":
        output = out_dir / f"{source.stem}.docx"
        try:
            run_command(["pdf2docx", "convert", str(source), "--docx_file", str(output)], cwd=out_dir)
        except ConversionError as exc:
            raise ConversionError("PDF-to-DOCX reconstruction failed; scanned PDFs should be OCR'd first.") from exc
        if not output.is_file() or output.stat().st_size == 0:
            raise ConversionError("PDF-to-DOCX reconstruction produced no output.")
        return output, None

    if suffix in OFFICE_EXTENSIONS and target in {"pdf", "docx", "txt"}:
        return office_convert(source, out_dir, target), None

    if suffix == target:
        return source, None

    raise ConversionError(f"Unsupported conversion: .{suffix} to {target}. See /api/capabilities for supported paths.")


def safe_download_name(filename: str) -> str:
    name = Path(filename or "upload").name
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", name).strip(" .")
    return (name or "upload")[:180]


@app.get("/api/health")
async def health():
    versions = {}
    for binary in ("soffice", "tesseract", "pdftoppm", "pdftotext", "ocrmypdf"):
        path = shutil.which(binary)
        versions[binary] = path is not None
    try:
        languages = pytesseract.get_languages(config="")
    except Exception:
        languages = []
    return {"ok": all(versions.values()), "service": APP_NAME, "engines": versions, "ocr_languages": sorted(languages)}


@app.get("/api/capabilities")
async def capabilities():
    return {
        "targets": sorted(ALLOWED_TARGETS),
        "input_extensions": sorted(ALLOWED_INPUTS),
        "ocr_languages": [lang for lang in OCR_LANGUAGES.split("+") if lang],
        "max_upload_mb": MAX_UPLOAD_MB,
        "max_dpi": 600,
        "note": "Office rendering uses this server's installed LibreOffice and fonts. Exact compatibility with Microsoft Office is not guaranteed.",
    }


@app.post("/api/convert")
async def convert_endpoint(
    file: UploadFile = File(...),
    target: str = Form(...),
    dpi: int = Form(200),
    language: str = Form("eng"),
    ocr: bool = Form(False),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    verify_api_key(x_api_key)
    original_name = safe_download_name(file.filename or "upload")
    suffix = Path(original_name).suffix.lower().lstrip(".")
    if suffix not in ALLOWED_INPUTS:
        raise HTTPException(status_code=415, detail=f"Unsupported input extension .{suffix or '(none)'}.")
    if target not in ALLOWED_TARGETS:
        raise HTTPException(status_code=422, detail="Unsupported target format.")
    if not 72 <= dpi <= 600:
        raise HTTPException(status_code=422, detail="DPI must be between 72 and 600.")
    needs_ocr_language = target in {"searchable-pdf", "visual-docx"} or (suffix in IMAGE_EXTENSIONS and target in {"txt", "docx"}) or (suffix == "pdf" and target == "txt" and ocr)
    if needs_ocr_language:
        installed_langs = set(OCR_LANGUAGES.split("+"))
        language_parts = language.split("+")
        if not language_parts or any(not re.fullmatch(r"[A-Za-z0-9_]+", part) or part not in installed_langs for part in language_parts):
            raise HTTPException(status_code=422, detail=f"OCR language must be selected from the server's configured models: {', '.join(sorted(installed_langs))}.")

    job_dir = Path(tempfile.mkdtemp(prefix="paperflow-"))
    source = job_dir / original_name
    try:
        total = 0
        with source.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=f"File exceeds the {MAX_UPLOAD_MB} MB upload limit.")
                out.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="The uploaded file is empty.")
        async with job_slots:
            try:
                output, _ = await asyncio.to_thread(convert, source, job_dir, target, dpi, language, ocr)
            except ConversionError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except Exception as exc:
                # Keep stack traces on the server only; never return paths or internals.
                print(f"Conversion failure ({original_name} -> {target}): {type(exc).__name__}: {exc}", flush=True)
                raise HTTPException(status_code=500, detail="The self-hosted conversion engine failed. Check the server log for details.") from exc
        media = "application/zip" if output.suffix == ".zip" else {
            "pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "txt": "text/plain; charset=utf-8", "jpg": "image/jpeg", "png": "image/png",
        }.get(output.suffix.lower().lstrip("."), "application/octet-stream")
        return FileResponse(
            output,
            media_type=media,
            filename=output.name,
            background=BackgroundTask(shutil.rmtree, job_dir, ignore_errors=True),
            headers={"X-Conversion-Engine": "Paperflow-self-hosted", "X-Content-Type-Options": "nosniff"},
        )
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        print(f"Upload failure ({original_name}): {type(exc).__name__}: {exc}", flush=True)
        raise HTTPException(status_code=500, detail="Upload or conversion failed.") from exc
    finally:
        await file.close()

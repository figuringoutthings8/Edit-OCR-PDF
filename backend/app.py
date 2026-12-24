from __future__ import annotations

import asyncio
import hmac
import math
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
import pikepdf
from docx import Document as WordDocument
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.shared import Inches, Pt
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image as PILImage
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from faithful_docx import pdf_to_faithful_docx as build_faithful_docx

APP_NAME = "Paperflow Self-Hosted Converter"
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "100"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
JOB_TIMEOUT_SECONDS = int(os.getenv("JOB_TIMEOUT_SECONDS", "180"))
MAX_CONCURRENT_JOBS = max(1, int(os.getenv("MAX_CONCURRENT_JOBS", "2")))
MAX_PDF_PAGES = max(1, int(os.getenv("MAX_PDF_PAGES", "100")))
MAX_VISUAL_DOCX_PAGES = max(1, int(os.getenv("MAX_VISUAL_DOCX_PAGES", "20")))
MAX_IMAGE_PIXELS = max(1_000_000, int(os.getenv("MAX_IMAGE_PIXELS", "30000000")))
MAX_IMAGE_FILES = max(1, min(10, int(os.getenv("MAX_IMAGE_FILES", "5"))))
MAX_OFFICE_UNPACKED_MB = max(10, int(os.getenv("MAX_OFFICE_UNPACKED_MB", "250")))
MAX_DPI = max(72, min(600, int(os.getenv("MAX_DPI", "600"))))
VISUAL_DOCX_DPI = max(72, min(MAX_DPI, int(os.getenv("VISUAL_DOCX_DPI", "300"))))
SCAN_DEFAULT_DPI = max(72, min(600, int(os.getenv("SCAN_DEFAULT_DPI", "300"))))
OCR_LANGUAGES = os.getenv("OCR_LANGUAGES", "eng")
API_KEY = os.getenv("PAPERFLOW_API_KEY", "").strip()
CORS_ORIGINS = [x.strip() for x in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",") if x.strip()]
ALLOWED_INPUTS = {"pdf", "doc", "docx", "odt", "rtf", "txt", "md", "ppt", "pptx", "odp", "xls", "xlsx", "ods", "csv", "png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp"}
ALLOWED_TARGETS = {"pdf", "docx", "txt", "jpg", "png", "searchable-pdf", "visual-docx", "visual-docx-justify"}
OFFICE_EXTENSIONS = {"doc", "docx", "odt", "rtf", "ppt", "pptx", "odp", "xls", "xlsx", "ods", "csv"}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp"}

class RequestBodyTooLarge(Exception):
    """The incoming multipart request exceeded its bounded size before parsing."""


app = FastAPI(title=APP_NAME, version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key"],
    expose_headers=["Content-Disposition", "X-Conversion-Engine"],
)
job_slots = asyncio.Semaphore(MAX_CONCURRENT_JOBS)


@app.middleware("http")
async def prevent_api_caching(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, private, max-age=0"
        response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


@app.exception_handler(RequestBodyTooLarge)
async def reject_oversized_request(request: Request, exc: RequestBodyTooLarge):
    return JSONResponse(status_code=413, content={"detail": f"Request exceeds the {MAX_UPLOAD_MB} MB upload limit."})


@app.middleware("http")
async def bound_conversion_request_body(request: Request, call_next):
    if request.method != "POST" or request.url.path != "/api/convert":
        return await call_next(request)
    maximum = MAX_UPLOAD_BYTES + 1024 * 1024  # allow multipart headers and field delimiters
    content_length = request.headers.get("content-length")
    declared_oversized = False
    if content_length:
        try:
            declared_oversized = int(content_length) > maximum
        except ValueError:
            pass  # The route returns a controlled 400 for malformed Content-Length.
    receive = request.receive
    received = 0

    async def receive_with_limit():
        nonlocal received
        if declared_oversized:
            request.scope.setdefault("state", {})["body_too_large"] = True
            raise RequestBodyTooLarge()
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > maximum:
                request.scope.setdefault("state", {})["body_too_large"] = True
                raise RequestBodyTooLarge()
        return message

    request._receive = receive_with_limit
    return await call_next(request)


class ConversionError(Exception):
    """An expected, user-correctable conversion failure."""


class TemporaryFileResponse(FileResponse):
    """Stream a conversion result and remove its temporary job folder in all cases."""

    def __init__(self, path: Path, *, cleanup_dir: Path, **kwargs):
        super().__init__(path, **kwargs)
        self.cleanup_dir = cleanup_dir

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            shutil.rmtree(self.cleanup_dir, ignore_errors=True)


def verify_api_key(provided: str | None) -> None:
    # No key is suitable only for loopback/private-network development.
    if API_KEY and (provided is None or not hmac.compare_digest(provided, API_KEY)):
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


def rendered_page_sort_key(path: Path) -> tuple[int, str]:
    match = re.search(r"-(\d+)\.[^.]+$", path.name)
    return (int(match.group(1)), path.name) if match else (0, path.name)


def get_pdf_page_count(source: Path, out_dir: Path) -> int:
    info = run_command(["pdfinfo", str(source)], cwd=out_dir).stdout
    match = re.search(r"^Pages:\s*(\d+)\s*$", info, re.MULTILINE)
    if not match:
        raise ConversionError("Could not read the PDF page count.")
    return int(match.group(1))


def get_pdf_page_sizes_pt(source: Path) -> list[tuple[float, float]]:
    """Read each full MediaBox in physical points, resolving inherited rotation and page boxes."""
    try:
        with pikepdf.open(source) as pdf:
            sizes = []
            for page in pdf.pages:
                # MediaBox and Rotate are inheritable page-tree attributes; page properties resolve them.
                box = page.mediabox
                if box is None:
                    box = page.cropbox
                x0, y0, x1, y1 = (float(value) for value in box)
                user_unit = float(page.obj.get("/UserUnit", 1))
                width, height = abs(x1 - x0) * user_unit, abs(y1 - y0) * user_unit
                rotation = int(page.rotation or 0) % 360
                if rotation in {90, 270}:
                    width, height = height, width
                if width <= 0 or height <= 0 or not math.isfinite(width + height):
                    return []
                sizes.append((width, height))
            return sizes
    except (OSError, pikepdf.PdfError, TypeError, ValueError):
        # Let Poppler handle recoverable PDFs; raster pixel dimensions remain a safe fallback.
        return []


def validate_image_size(source: Path) -> int:
    try:
        with PILImage.open(source) as image:
            width, height = image.size
            frames = getattr(image, "n_frames", 1)
    except Exception as exc:
        raise ConversionError("The uploaded image is invalid or unsupported.") from exc
    if width < 1 or height < 1 or width * height * max(1, frames) > MAX_IMAGE_PIXELS:
        raise ConversionError(f"Image dimensions or total frame area exceed this server's {MAX_IMAGE_PIXELS:,}-pixel safety limit. Resize the image and try again.")
    if frames > 20:
        raise ConversionError("Animated or multi-frame images are limited to 20 frames per conversion.")
    return frames


def validate_office_archive(source: Path) -> None:
    zipped_formats = {"docx", "pptx", "xlsx", "odt", "odp", "ods"}
    if source.suffix.lower().lstrip(".") not in zipped_formats:
        return
    max_unpacked = MAX_OFFICE_UNPACKED_MB * 1024 * 1024
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > 2048:
                raise ConversionError("Office document contains too many embedded archive entries.")
            expanded = 0
            for entry in entries:
                if entry.flag_bits & 1:
                    raise ConversionError("Encrypted Office archives are not supported.")
                expanded += entry.file_size
                if expanded > max_unpacked:
                    raise ConversionError(f"Office document expands beyond the server's {MAX_OFFICE_UNPACKED_MB} MB safety limit.")
                if entry.file_size > 1024 * 1024 and entry.file_size > max(1, entry.compress_size) * 500:
                    raise ConversionError("Office document contains a suspiciously compressed archive entry.")
    except ConversionError:
        raise
    except (zipfile.BadZipFile, OSError) as exc:
        raise ConversionError("The Office document archive is invalid or damaged.") from exc


def image_dpi(source: Path) -> tuple[float, float] | None:
    try:
        with PILImage.open(source) as image:
            dpi = image.info.get("dpi")
    except Exception:
        return None
    if not isinstance(dpi, (tuple, list)) or len(dpi) < 2:
        return None
    try:
        x_dpi, y_dpi = float(dpi[0]), float(dpi[1])
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x_dpi) or not math.isfinite(y_dpi) or x_dpi <= 0 or y_dpi <= 0:
        return None
    return x_dpi, y_dpi


def image_to_pdf(source: Path, out_dir: Path) -> Path:
    output = out_dir / f"{source.stem}.pdf"
    source_dpi = image_dpi(source)
    effective_dpi = source_dpi or (SCAN_DEFAULT_DPI, SCAN_DEFAULT_DPI)
    if source.suffix.lower() in {".jpg", ".jpeg", ".png", ".tif", ".tiff"}:
        try:
            if source_dpi:
                pdf_bytes = img2pdf.convert(str(source))
            else:
                def layout_at_scan_dpi(width_px, height_px, _input_dpi):
                    return img2pdf.default_layout_fun(width_px, height_px, effective_dpi)
                pdf_bytes = img2pdf.convert(str(source), layout_fun=layout_at_scan_dpi)
            output.write_bytes(pdf_bytes)
            return output
        except Exception:
            # Pillow normalization below handles decoder-supported nonstandard images.
            pass
    try:
        with PILImage.open(source) as image:
            frames = []
            for frame in range(getattr(image, "n_frames", 1)):
                image.seek(frame)
                rgba = image.convert("RGBA")
                white_background = PILImage.new("RGBA", rgba.size, (255, 255, 255, 255))
                white_background.alpha_composite(rgba)
                frames.append(white_background.convert("RGB"))
            if not frames:
                raise ConversionError("No image frames were found.")
            frames[0].save(output, "PDF", save_all=True, append_images=frames[1:], resolution=effective_dpi[0])
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError("This image could not be decoded by the local image engine.") from exc
    return output


def images_to_pdf(sources: list[Path], out_dir: Path) -> Path:
    if not sources:
        raise ConversionError("Choose at least one scanned image.")
    if len(sources) == 1:
        return image_to_pdf(sources[0], out_dir)
    page_pdfs = [image_to_pdf(source, out_dir) for source in sources]
    first_stem = re.sub(r"^\d+[-_]", "", sources[0].stem)
    output = out_dir / f"{first_stem or 'scans'}-combined.pdf"
    run_command(["pdfunite", *[str(page) for page in page_pdfs], str(output)], cwd=out_dir)
    if not output.is_file() or output.stat().st_size == 0:
        raise ConversionError("Could not combine the scanned images into a PDF.")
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


def create_faithful_pdf_docx(source: Path, out_dir: Path, dpi: int, language: str, max_pages: int, justify_body: bool = False) -> Path:
    prefix = out_dir / f"{source.stem}-editable-page"
    run_command(["pdftoppm", "-r", str(dpi), "-png", str(source), str(prefix)], cwd=out_dir)
    pages = sorted(out_dir.glob(f"{prefix.name}-*.png"), key=rendered_page_sort_key)
    if not pages:
        raise ConversionError("PDF renderer produced no pages for editable Word export.")
    if len(pages) > max_pages:
        raise ConversionError(f"Editable Word export is limited to {max_pages} pages on this server.")
    try:
        page_sizes = get_pdf_page_sizes_pt(source)
        return build_faithful_docx(source, pages, out_dir, dpi, language, page_sizes_pt=page_sizes, justify_body=justify_body)
    except RuntimeError as exc:
        raise ConversionError(str(exc)) from exc


def pdf_to_editable_docx(source: Path, out_dir: Path, dpi: int, language: str) -> tuple[Path, bool]:
    """Use native layout reconstruction when possible; OCR-rebuild scanned pages in place otherwise."""
    output = out_dir / f"{source.stem}.docx"
    extracted = run_command(["pdftotext", "-layout", str(source), "-"], cwd=out_dir).stdout
    page_texts = extracted.split("\f")
    if page_texts and not page_texts[-1].strip():
        page_texts.pop()
    if not page_texts:
        page_texts = [""]
    scanned_pages = [i for i, text in enumerate(page_texts) if len(re.sub(r"\s", "", text)) < 20]
    if not scanned_pages:
        try:
            run_command(["pdf2docx", "convert", str(source), "--docx_file", str(output)], cwd=out_dir)
        except ConversionError as exc:
            raise ConversionError("PDF-to-DOCX reconstruction failed. Try the editable scan reconstruction option.") from exc
        if not output.is_file() or output.stat().st_size == 0:
            raise ConversionError("PDF-to-DOCX reconstruction produced no output.")
        # pdf2docx ignores OCR-only/invisible text layers; verify its actual output before returning it.
        word = WordDocument(output)
        word_text = "".join(p.text for p in word.paragraphs)
        word_text += "".join(cell.text for table in word.tables for row in table.rows for cell in row.cells)
        if word_text.strip():
            return output, False
    # OCRmyPDF's searchable text is invisible and pdf2docx drops it, so render and create native
    # editable text boxes at the OCR positions over a cleaned page image instead of returning a blank DOCX.
    render_dpi = min(max(200, dpi), min(MAX_DPI, 300))
    overlay = create_faithful_pdf_docx(source, out_dir, render_dpi, language, MAX_PDF_PAGES)
    return overlay, True


def pdf_to_visual_docx(source: Path, out_dir: Path, dpi: int, language: str, justify_body: bool = False) -> Path:
    """Preserve scan artwork and place OCR text, optionally normalizing body alignment and spacing."""
    return create_faithful_pdf_docx(source, out_dir, dpi, language, MAX_VISUAL_DOCX_PAGES, justify_body)


def render_pdf(source: Path, out_dir: Path, target: str, dpi: int) -> Path:
    prefix = out_dir / f"{source.stem}-page"
    fmt = "jpeg" if target == "jpg" else "png"
    args = ["pdftoppm", "-r", str(dpi), f"-{fmt}"]
    if target == "jpg":
        args += ["-jpegopt", "quality=95"]
    args += [str(source), str(prefix)]
    run_command(args, cwd=out_dir)
    pages = sorted(out_dir.glob(f"{prefix.name}-*.{fmt}"), key=rendered_page_sort_key)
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
    if target in {"visual-docx", "visual-docx-justify"}:
        # The visual Word tool also normalizes OCR body margins, justification, and spacing;
        # the paired variant additionally returns a matching PDF.
        normalize_body = target in {"visual-docx", "visual-docx-justify"}
        return_pdf = target == "visual-docx-justify"
        # Normalize every supported source into PDF first so the page's physical size,
        # margins, and layout are rendered as artwork before OCR text is overlaid.
        visual_source = source
        if suffix in OFFICE_EXTENSIONS:
            visual_source = office_convert(source, out_dir, "pdf")
        elif suffix in IMAGE_EXTENSIONS:
            visual_source = image_to_pdf(source, out_dir)
        elif suffix in {"txt", "md"}:
            visual_source = text_to_pdf(source, out_dir)
        elif suffix != "pdf":
            raise ConversionError(f"Visual Word export does not support .{suffix} input.")
        page_count = get_pdf_page_count(visual_source, out_dir)
        if page_count > MAX_PDF_PAGES:
            raise ConversionError(f"This server limits documents to {MAX_PDF_PAGES} pages per job.")
        if page_count > MAX_VISUAL_DOCX_PAGES:
            raise ConversionError(f"Visual Word export is limited to {MAX_VISUAL_DOCX_PAGES} pages on this server.")
        word_file = pdf_to_visual_docx(visual_source, out_dir, dpi, language, normalize_body)
        if not return_pdf:
            return word_file, None
        pdf_file = office_convert(word_file, out_dir, "pdf")
        archive = out_dir / f"{source.stem}-justified-output.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output_zip:
            output_zip.write(word_file, arcname=f"{source.stem}-justified.docx")
            output_zip.write(pdf_file, arcname=f"{source.stem}-justified.pdf")
        return archive, None

    if suffix == "pdf":
        page_count = get_pdf_page_count(source, out_dir)
        if page_count > MAX_PDF_PAGES:
            raise ConversionError(f"This server limits PDFs to {MAX_PDF_PAGES} pages per job.")
    if suffix == target:
        return source, None
    if target == "searchable-pdf":
        if suffix != "pdf":
            raise ConversionError("Searchable PDF output requires a PDF input.")
        output = out_dir / f"{source.stem}-searchable.pdf"
        run_command(["ocrmypdf", "--redo-ocr", "--optimize", "0", "--output-type", "pdf", "-l", language, str(source), str(output)], cwd=out_dir)
        if not output.is_file() or output.stat().st_size == 0:
            raise ConversionError("OCR did not produce a searchable PDF.")
        return output, None

    if target in {"jpg", "png"} and suffix == "pdf":
        return render_pdf(source, out_dir, target, dpi), None

    if suffix == "pdf" and target == "txt":
        output = out_dir / f"{source.stem}.txt"
        run_command(["pdftotext", "-layout", str(source), str(output)], cwd=out_dir)
        if use_ocr and not output.read_text(encoding="utf-8", errors="replace").strip():
            searchable = out_dir / f"{source.stem}-ocr.pdf"
            run_command(["ocrmypdf", "--skip-text", "--output-type", "pdf", "-l", language, str(source), str(searchable)], cwd=out_dir)
            run_command(["pdftotext", "-layout", str(searchable), str(output)], cwd=out_dir)
        return output, None

    if suffix in IMAGE_EXTENSIONS and target in {"txt", "docx"}:
        return ocr_image(source, out_dir, target, language), None

    if suffix in IMAGE_EXTENSIONS and target == "pdf":
        return image_to_pdf(source, out_dir), None

    if suffix in {"txt", "md"} and target == "pdf":
        return text_to_pdf(source, out_dir), None

    if suffix == "pdf" and target == "docx":
        output, used_ocr = pdf_to_editable_docx(source, out_dir, dpi, language)
        return output, "ocr" if used_ocr else None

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
    for binary in ("soffice", "tesseract", "pdftoppm", "pdftotext", "pdfinfo", "pdfunite", "ocrmypdf"):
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
        "max_dpi": MAX_DPI,
        "max_pdf_pages": MAX_PDF_PAGES,
        "max_visual_docx_pages": MAX_VISUAL_DOCX_PAGES,
        "visual_docx_dpi": VISUAL_DOCX_DPI,
        "scan_default_dpi": SCAN_DEFAULT_DPI,
        "max_image_pixels": MAX_IMAGE_PIXELS,
        "max_image_files": MAX_IMAGE_FILES,
        "note": "Office rendering uses this server's installed LibreOffice and fonts. Exact compatibility with Microsoft Office is not guaranteed.",
    }


@app.post("/api/convert")
async def convert_endpoint(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    verify_api_key(x_api_key)
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            declared_size = int(content_length)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header.") from exc
        if declared_size < 0:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header.")
        if declared_size > MAX_UPLOAD_BYTES + 1024 * 1024:
            raise HTTPException(status_code=413, detail=f"Request exceeds the {MAX_UPLOAD_MB} MB upload limit.")
    try:
        form = await request.form(max_files=MAX_IMAGE_FILES, max_fields=8, max_part_size=64 * 1024)
    except RequestBodyTooLarge:
        raise
    except Exception as exc:
        if request.scope.get("state", {}).get("body_too_large"):
            raise RequestBodyTooLarge() from exc
        raise HTTPException(status_code=400, detail="Invalid or excessive multipart form data.") from exc
    uploads = form.getlist("files")
    single_upload = form.get("file")
    if uploads and single_upload:
        await form.close()
        raise HTTPException(status_code=422, detail="Upload images either as a batch or as a single file, not both.")
    if not uploads and single_upload is not None:
        uploads = [single_upload]
    if not uploads or any(not hasattr(item, "read") or not getattr(item, "filename", None) for item in uploads):
        await form.close()
        raise HTTPException(status_code=422, detail="At least one file upload is required.")
    target = form.get("target")
    if not isinstance(target, str):
        await form.close()
        raise HTTPException(status_code=422, detail="A conversion target is required.")
    try:
        dpi = int(form.get("dpi", "200"))
    except (TypeError, ValueError) as exc:
        await form.close()
        raise HTTPException(status_code=422, detail="DPI must be an integer.") from exc
    language = form.get("language", "eng")
    if not isinstance(language, str):
        await form.close()
        raise HTTPException(status_code=422, detail="OCR language must be text.")
    ocr = str(form.get("ocr", "false")).lower() in {"true", "1", "yes", "on"}
    original_names = [safe_download_name(item.filename or "upload") for item in uploads]
    suffixes = [Path(name).suffix.lower().lstrip(".") for name in original_names]
    original_name = original_names[0]
    suffix = suffixes[0]
    unsupported = next((ext for ext in suffixes if ext not in ALLOWED_INPUTS), None)
    if unsupported is not None:
        await form.close()
        raise HTTPException(status_code=415, detail=f"Unsupported input extension .{unsupported or '(none)'}.")
    if len(uploads) > 1 and (target != "pdf" or any(ext not in IMAGE_EXTENSIONS for ext in suffixes)):
        await form.close()
        raise HTTPException(status_code=422, detail="Batch uploads are supported for scanned images combined into PDF only.")
    if target not in ALLOWED_TARGETS:
        await form.close()
        raise HTTPException(status_code=422, detail="Unsupported target format.")
    if not 72 <= dpi <= MAX_DPI:
        await form.close()
        raise HTTPException(status_code=422, detail=f"DPI must be between 72 and {MAX_DPI} on this server.")
    if target in {"visual-docx", "visual-docx-justify"} and dpi > VISUAL_DOCX_DPI:
        await form.close()
        raise HTTPException(status_code=422, detail=f"Visual DOCX rendering is limited to {VISUAL_DOCX_DPI} DPI on this server.")
    needs_ocr_language = target in {"searchable-pdf", "visual-docx", "visual-docx-justify"} or (suffix in IMAGE_EXTENSIONS and target in {"txt", "docx"}) or (suffix == "pdf" and target == "docx") or (suffix == "pdf" and target == "txt" and ocr)
    if needs_ocr_language:
        installed_langs = set(OCR_LANGUAGES.split("+"))
        language_parts = language.split("+")
        if not language_parts or any(not re.fullmatch(r"[A-Za-z0-9_]+", part) or part not in installed_langs for part in language_parts):
            await form.close()
            raise HTTPException(status_code=422, detail=f"OCR language must be selected from the server's configured models: {', '.join(sorted(installed_langs))}.")

    job_dir = Path(tempfile.mkdtemp(prefix="paperflow-"))
    response_owns_job = False
    sources: list[Path] = []
    try:
        total = 0
        image_page_count = 0
        for index, (upload, name, extension) in enumerate(zip(uploads, original_names, suffixes)):
            stored_name = name if len(uploads) == 1 else f"{index + 1:03d}-{name}"
            source = job_dir / stored_name
            current_size = 0
            with source.open("wb") as out:
                while chunk := await upload.read(1024 * 1024):
                    current_size += len(chunk)
                    total += len(chunk)
                    if total > MAX_UPLOAD_BYTES:
                        raise HTTPException(status_code=413, detail=f"Combined upload exceeds the {MAX_UPLOAD_MB} MB limit.")
                    out.write(chunk)
            if current_size == 0:
                raise HTTPException(status_code=400, detail=f"The uploaded file '{name}' is empty.")
            if extension in IMAGE_EXTENSIONS:
                try:
                    image_page_count += validate_image_size(source)
                except ConversionError as exc:
                    raise HTTPException(status_code=422, detail=f"{name}: {exc}") from exc
            if extension in OFFICE_EXTENSIONS:
                try:
                    validate_office_archive(source)
                except ConversionError as exc:
                    raise HTTPException(status_code=422, detail=f"{name}: {exc}") from exc
            sources.append(source)
        if target == "pdf" and all(ext in IMAGE_EXTENSIONS for ext in suffixes) and image_page_count > MAX_PDF_PAGES:
            raise HTTPException(status_code=422, detail=f"This server limits generated PDFs to {MAX_PDF_PAGES} scanned pages.")
        async with job_slots:
            try:
                if len(sources) > 1:
                    output = await asyncio.to_thread(images_to_pdf, sources, job_dir)
                else:
                    output, _ = await asyncio.to_thread(convert, sources[0], job_dir, target, dpi, language, ocr)
            except ConversionError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except Exception as exc:
                # Avoid logging uploaded names, content, or raw engine details.
                print(f"Conversion failure (target={target}): {type(exc).__name__}", flush=True)
                raise HTTPException(status_code=500, detail="The self-hosted conversion engine failed. Temporary job files were removed.") from exc
        media = "application/zip" if output.suffix == ".zip" else {
            "pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "txt": "text/plain; charset=utf-8", "jpg": "image/jpeg", "png": "image/png",
        }.get(output.suffix.lower().lstrip("."), "application/octet-stream")
        response = TemporaryFileResponse(
            output,
            cleanup_dir=job_dir,
            media_type=media,
            filename=output.name,
            headers={
                "X-Conversion-Engine": "Paperflow-self-hosted",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store, private, max-age=0",
                "Pragma": "no-cache",
            },
        )
        response_owns_job = True
        return response
    except HTTPException:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(job_dir, ignore_errors=True)
        print(f"Upload failure: {type(exc).__name__}", flush=True)
        raise HTTPException(status_code=500, detail="Upload or conversion failed.") from exc
    finally:
        if not response_owns_job:
            shutil.rmtree(job_dir, ignore_errors=True)
        await form.close()


if os.getenv("PAPERFLOW_SERVE_FRONTEND", "").strip().lower() in {"1", "true", "yes"}:
    frontend_dir = Path(__file__).resolve().parent / "static"
    if not (frontend_dir / "index.html").is_file():
        raise RuntimeError("PAPERFLOW_SERVE_FRONTEND is enabled but the built frontend is missing.")
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")

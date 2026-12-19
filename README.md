# Paperflow — self-hosted document conversion & OCR

Paperflow now has two engines:

1. **Browser engine** — continues to process supported files in the browser with no document upload.
2. **Self-hosted engine** — an API and workers that you run on your own computer or server. It does not call iLovePDF, Microsoft Graph, Google, or any hosted conversion/OCR API. Use the **Engine** control in the header to choose it, set your server URL/API key, and test its health.

The self-hosted stack is built from locally running open-source components: LibreOffice for office document rendering, OCRmyPDF + Tesseract for OCR/searchable PDFs, Poppler for PDF rendering/text extraction, Pillow/img2pdf for images, and FastAPI for the app's own conversion API. Dependency packages and container base images are downloaded when you build the stack; conversions and OCR then run inside your own containers. OCR language data is included in the backend image (English, Spanish, French, German).

## Run the complete self-hosted app

Install Docker Engine and the Docker Compose plugin on your own computer/server, then from the repository root:

```sh
cp .env.example .env
# Optional but recommended if anything besides loopback can reach the app:
# put a long random value in PAPERFLOW_API_KEY (for example: openssl rand -hex 32)
docker compose up --build -d
```

Open **http://127.0.0.1:8080**. In the Engine panel choose **Test connection**, then **Use my server**. The API key is optional on loopback development; if configured in `.env`, enter the same key in the Engine panel. The browser keeps that key only in the current tab's `sessionStorage`; the endpoint preference is saved locally.

The frontend container serves the website and proxies `/api` to the private backend container. The conversion API is not exposed as a separate public port. By default the website binds only to `127.0.0.1`, which is deliberate. For remote/LAN use, configure a firewall, TLS reverse proxy, strong `PAPERFLOW_API_KEY`, and the exact `CORS_ORIGINS` if the frontend is hosted on a different origin. Do not expose an unauthenticated conversion endpoint directly to the public internet. Files are streamed into an isolated temporary job directory and removed after the response; uploads default to a 100 MB server cap and conversions have a 180-second time limit. Set `MAX_UPLOAD_MB`, `MAX_CONCURRENT_JOBS`, `JOB_TIMEOUT_SECONDS`, and `OCR_LANGUAGES` in `.env` to tune your own machine. `docker compose logs -f backend` shows engine errors.

### Run the API without the bundled frontend

The API docs and health information are at `/api/docs` and `/api/health` on your own API origin. For local development, start the backend on port 8000 and Vite on 5173; Vite proxies `/api` to the backend. Install system tools listed in `backend/Dockerfile` first, then:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r backend/requirements-dev.txt
cd backend && uvicorn app:app --host 0.0.0.0 --port 8000
```

The Docker Compose route is the recommended path because it installs the native conversion tools and OCR models together, with predictable versions.

## Self-hosted API formats

`POST /api/convert` takes multipart fields `file`, `target`, and optional `dpi`, `language`, and `ocr`. Supported targets are `pdf`, `docx`, `txt`, `jpg`, `png`, and `searchable-pdf`. The web UI maps its conversion tools to these targets. Multipage PDF → image conversions return a ZIP. `/api/capabilities` reports the configured language models and upload limit. `X-API-Key` is checked when `PAPERFLOW_API_KEY` is set.

- DOC/DOCX/ODT/RTF/PPT/PPTX/ODS/XLS/XLSX/CSV → PDF/TXT/DOCX uses the locally installed LibreOffice modules.
- PDF → PNG/JPG uses local Poppler; PDF → DOCX uses `pdf2docx` reconstruction; PDF → TXT uses `pdftotext`.
- Scanned PDF → searchable PDF uses local OCRmyPDF/Tesseract. Image → TXT uses local Tesseract; image → PDF embeds the image locally.

## Fidelity: what the self-hosted stack can and cannot promise

This removes dependence on **conversion API providers**, but not on the existence of format engines: Paperflow runs open-source engines that implement the formats. LibreOffice is not Microsoft Word, so fonts, pagination, and complex Office features can still render differently. Install fonts you are licensed to use in the backend image if you need them; the included Carlito/Caladea fonts are common metric-compatible substitutes, not a claim of perfect Microsoft Office equivalence. PDF → DOCX is a reconstruction and can reflow. OCR recognizes words; it cannot recover the editable source layout.

For a strict visual-copy workflow, render with a pinned, known renderer and font set, export lossless raster pages at a declared DPI, and compare output/reference pages with a pixel-difference check. That can make the *flattened artwork* match at that resolution, but it sacrifices true text/vector editing and is not identical at arbitrary zoom. Paperflow's PDF → PNG tool uses a lossless 200-DPI raster render; image pages in an OCR'd PDF retain the original artwork with a recognized text layer. No app can guarantee both arbitrary cross-format pixel identity and full semantic editability because reflowable documents and fixed-layout pages encode different things.

## GitHub Pages

GitHub Pages can host only the static browser engine. It cannot run LibreOffice, Poppler, Tesseract, or the FastAPI backend. If you keep the UI on Pages, set the Engine URL to a server that **you** operate, enable HTTPS, configure that backend's CORS allowlist for the Pages origin, and protect it with an API key. For the simplest private deployment with no separate hosting company, run the entire Compose stack on your own computer/server and access it over your local network or your own secured connection.

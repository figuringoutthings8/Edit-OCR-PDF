# Paperflow — self-hosted document conversion & OCR

Paperflow provides a browser interface and a self-hosted document-processing backend. Its Render deployment serves both from one Render Free service and runs the open-source engines there: LibreOffice for office documents, OCRmyPDF + Tesseract for OCR/searchable PDFs, Poppler for PDF rendering/text extraction, and Pillow/img2pdf for images. It does not send documents to third-party conversion or OCR providers.

The English OCR worker and language model are included in the browser build. Dependency packages and base images are downloaded when building; document processing itself runs locally in the browser or on the server you configure.

## Run the complete stack yourself

Install Docker Engine and the Docker Compose plugin on your own computer/server, then:

```sh
cp .env.example .env
docker compose up --build -d
```

Open **http://127.0.0.1:8080** and use the **Engine** control. If you set `PAPERFLOW_API_KEY` in `.env`, enter that same key in the Engine panel. On loopback the key is optional; do not expose an unauthenticated endpoint to the public internet. The API is private behind the frontend container. Uploaded files are put in a temporary job folder and removed after the response. See `.env.example` to tune upload size, timeouts, OCR languages, and worker concurrency.

## Deploy the complete app on Render Free (one service)

The Render Blueprint builds the React interface and the self-hosted Python conversion engine into **one Render web service**. Open the service's `https://<service>.onrender.com` URL and the interface is ready; it automatically uses the backend on that same origin. There is no Cloudflare site to configure, no external conversion/OCR provider, and no API key to paste into the UI. The app's own `/api` routes are internal plumbing between its interface and its local engines—not a third-party conversion API.

1. In Render, select **New → Blueprint**, connect this repository/branch, and deploy `render.yaml`.
2. Wait for the Docker build and health check at `/api/health` to pass.
3. Open the service URL. The app starts in **your self-hosted engine** mode and sends jobs to the local LibreOffice, OCRmyPDF/Tesseract, and Poppler binaries in that same service.

The Blueprint uses Render's **Free** plan with resource limits: 10 MB combined uploads, one conversion at a time, up to 5 scanned images per PDF, at most 5 PDF pages (including visual DOCX), 12 megapixels per image, and 300-DPI visual Word rendering. Keep these settings for Free; they reduce, but cannot eliminate, memory and timeout failures. OCR works for small documents. Render Free has 512 MB RAM, limited CPU and ephemeral storage, spins down after 15 minutes without traffic, and can take about a minute to wake. No persistent disk is used; temporary job files are deleted after responses. See [Render Free limits](https://render.com/docs/free) and [compute plans](https://render.com/docs/compute-plans).

The service does not require `PAPERFLOW_API_KEY` because the UI and backend share one origin and the Render Blueprint intentionally leaves authentication unset. Treat the service URL as public: anyone who finds it can submit jobs, within the listed limits. Do not add a secret to the frontend build; browser-delivered secrets are not private.

For local Docker Compose use, follow the section above. Cloudflare or another static host is not required for the Render deployment.

## Supported conversions

The Render-hosted interface sends conversion requests to its own same-origin backend; there is no separate API account, API key, or external conversion provider to configure. A browser needs this built-in server connection to hand documents to Render for processing.

- DOC/DOCX/ODT/RTF/PPT/PPTX/ODS/XLS/XLSX/CSV → PDF/TXT/DOCX uses local LibreOffice.
- PDF → JPG/PNG uses local Poppler. PDF → editable DOCX uses `pdf2docx` for selectable-text PDFs; if a page is scan-only, the self-hosted engine OCRs it into editable text rather than returning only an image. Browser mode likewise runs its bundled local OCR on scan-only pages. OCR fallback restores words, not original page layout; choose visual DOCX when artwork fidelity matters. PDF → TXT uses `pdftotext`.
- PDF → **visual DOCX** works in browser mode with bundled local English OCR (up to 20 pages and a browser memory budget), or on the self-hosted engine (300 DPI by default on the Render Free Blueprint). Both render page artwork and overlay OCR-recognized text boxes at page positions for in-place editing. Confident OCR glyphs are cleaned from the backing image; logos, seals, watermarks, signatures, and other raster details remain artwork. OCR may misread words, infer fonts imperfectly, or shift line breaks; proofread and visually review the output.
- Scanned PDF → searchable PDF uses OCRmyPDF/Tesseract, redoes existing hidden OCR text when present, and avoids automatic rotation, deskewing, and image optimization to minimize changes to page artwork. Image → TXT uses Tesseract. JPEG/PNG/TIFF → PDF uses img2pdf's lossless embedding path where possible; scanner DPI metadata is kept, and images without DPI metadata default to a 300-DPI page size. WEBP/BMP are decoded locally and rasterized.

## Visual fidelity: precise trade-off

The visual DOCX keeps a page-sized scan as artwork and overlays positioned OCR text boxes in the same places, so recognized words can be edited in place rather than in a separate transcript. Text pixels are cleaned from the artwork only where confident OCR detects them; seals, handwriting, faint marks, and other raster details generally remain part of the scan. OCR confidence, image quality, font inference, and Word's layout engine affect the result, so review and correct it in Word. No cross-format tool can guarantee both arbitrary in-place editability and pixel-identical appearance for every source document.

For an original scanned PDF, **Make PDF searchable** is the closest match: it keeps the PDF's page artwork and adds an invisible recognized text layer. A visual DOCX keeps rendered page artwork in a Word container, not the original vector instructions (300 DPI in the current Render Free configuration). PDF-to-PNG is lossless at its chosen 200-DPI render; zooming beyond that can reveal raster pixels. OCR is recognition and may need proofreading.

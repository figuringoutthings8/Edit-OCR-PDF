# Paperflow — self-hosted document conversion & OCR

Paperflow provides a browser interface and a self-hosted document-processing backend. Its Render deployment serves both from one Render Free service and runs the open-source engines there: LibreOffice for office documents, OCRmyPDF + Tesseract for OCR/searchable PDFs, Poppler for PDF rendering/text extraction, and Pillow/img2pdf for images. It does not send documents to third-party conversion or OCR providers.

The English OCR worker and language model are included in the browser build. Dependency packages and base images are downloaded when building; document processing itself runs locally in the browser or on the server you configure. Paperflow does not keep a conversion history or save document contents in browser storage.

## Run the complete stack yourself

Install Docker Engine and the Docker Compose plugin on your own computer/server, then:

```sh
cp .env.example .env
docker compose up --build -d
```

Open **http://127.0.0.1:8080** and use the **Engine** control. If you set `PAPERFLOW_API_KEY` in `.env`, enter that same key in the Engine panel. The API is private behind the frontend container. Uploaded files are put in a temporary job folder and removed after the response. See `.env.example` to tune upload size, timeouts, OCR languages, and worker concurrency.

## Deploy the complete app on Render Free (one service)

The Render Blueprint builds the React interface and the self-hosted Python conversion engine into **one Render web service**. Open the service's `https://<service>.onrender.com` URL and the interface is ready; it automatically uses the backend on that same origin. There is no Cloudflare site to configure, no external conversion/OCR provider, and no API key to paste into the UI. The app's own `/api` routes are internal plumbing between its interface and its local engines—not a third-party conversion API. CORS is enabled for browser frontends hosted on a separate origin too, so all server-backed file types can still use the same conversion engines.

1. In Render, select **New → Blueprint**, connect this repository/branch, and deploy `render.yaml`.
2. Wait for the Docker build and health check at `/api/health` to pass.
3. Open the service URL. The app starts in **your self-hosted engine** mode and sends jobs to the local LibreOffice, OCRmyPDF/Tesseract, and Poppler binaries in that same service.

GitHub Actions runs frontend tests and build/type checks only; Render handles the web-service deployment. No GitHub Pages site is required.

The Blueprint uses Render's **Free** plan with resource limits: 10 MB combined uploads, one conversion at a time, up to 5 scanned images per PDF, at most 5 PDF pages (including visual DOCX), 12 megapixels per image, and 300-DPI visual Word rendering. Keep these settings for Free; they reduce, but cannot eliminate, memory and timeout failures. OCR works for small documents. The backend image uses Debian Trixie and enforces Ghostscript 10.02.1 or newer for OCRmyPDF reliability. Render Free has 512 MB RAM, limited CPU and ephemeral storage, spins down after 15 minutes without traffic, and can take about a minute to wake. No persistent disk is used; temporary job files are deleted after responses. See [Render Free limits](https://render.com/docs/free) and [compute plans](https://render.com/docs/compute-plans).

The Render service has no sign-in: anyone with its URL can submit jobs, within the listed limits. Browser CORS is restricted to the deployed app origin; if hosting the UI separately, configure `CORS_ORIGINS` with that exact origin rather than `*`. CORS is not authentication—direct API clients can still submit jobs. Multipart request bodies are capped while streaming, before parsing, to limit oversized or chunked-upload resource exhaustion. Responses include anti-framing, MIME-sniffing, and referrer-policy headers. Documents are processed on Render for server-engine conversions, but are written only to a temporary per-job folder and deleted after the response is sent; failed jobs also clean up their temporary folder. API responses are marked `no-store`, and conversion error logs do not record uploaded file names. Render uses ephemeral storage with no persistent disk configured.

Paperflow does not save uploaded files, extracted text, conversion results, recent-file history, engine settings, or API keys in browser storage. Active file and result data live only in the open page and are cleared when you download the result; refreshing or closing the page discards any remaining in-memory work. Settings you enter in the Engine panel are also cleared on refresh. The downloaded output remains in your device's Downloads folder because you chose to save it; delete that file yourself if you no longer want it.

For local Docker Compose use, follow the section above. Cloudflare or another static host is not required for the Render deployment.

## Supported conversions

The Render-hosted interface sends conversion requests to its own same-origin backend; there is no separate API account, API key, or external conversion provider to configure. A browser needs this built-in server connection to hand documents to Render for processing.

- DOC/DOCX/ODT/RTF/PPT/PPTX/ODS/XLS/XLSX/CSV → PDF/TXT/DOCX uses local LibreOffice.
- PDF → JPG/PNG uses local Poppler. PDF → editable DOCX uses `pdf2docx` for selectable-text PDFs; if a page is scan-only, the self-hosted engine OCRs it into editable text rather than returning only an image. Browser mode likewise runs its bundled local OCR on scan-only pages. OCR fallback restores words, not original page layout; choose visual DOCX when artwork fidelity matters. PDF → TXT uses `pdftotext`.
- **Preserve original Office file** makes an unchanged copy of DOC/DOCX/ODT/RTF, PPT/PPTX/ODP, XLS/XLSX/ODS, or CSV without passing it through LibreOffice. This is the lossless native-package preservation choice: slide objects, workbook cells/formulas, charts, styles, and embedded objects stay in their original format. It does not convert or OCR the file.
- **Any supported document → visual DOCX** accepts PDF, DOC/DOCX/ODT/RTF, PPT/PPTX/ODP, XLS/XLSX/ODS/CSV, common raster images, TXT, and MD on the self-hosted engine. Existing DOCX inputs are copied as native Word packages so their existing paragraphs, tables, styles, headers, footers, drawings, relationships, and embedded objects are not flattened by a PDF round-trip. Other Office formats are currently rendered to PDF with LibreOffice; images and text are normalized to PDF before page rendering. The rendered source page size, padding, and margins are preserved visually as full-page artwork, while OCR overlays confidently recognized text at page-relative positions, including text in headers and footers. Logos, watermarks, handwritten signatures, images, and other non-text details remain in the artwork where OCR cleanup can distinguish them. Text boxes are positioned rather than flowing paragraphs. Line alignment is estimated from page-relative geometry (left, centered, or right); font family and complex paragraph semantics remain approximate. Browser mode can process PDF, supported images, TXT, and MD locally; Office formats require the server to render the original layout. If a server connection fails for a PDF or supported browser-readable input, visual DOCX can retry locally; unsupported Office formats do not silently fall back to a layout-losing conversion. OCR may misread words, infer fonts imperfectly, or shift line breaks; Office rendering also depends on installed fonts and LibreOffice compatibility, so proofread and visually review the output. Plain text/Markdown has no source page margins, so the converter applies its own page layout.
- Scanned PDF → searchable PDF uses OCRmyPDF/Tesseract, redoes existing hidden OCR text when present, and avoids automatic rotation, deskewing, and image optimization to minimize changes to page artwork. Image → TXT uses Tesseract. JPEG/PNG/TIFF → PDF uses img2pdf's lossless embedding path where possible; scanner DPI metadata is kept, and images without DPI metadata default to a 300-DPI page size. WEBP/BMP are decoded locally and rasterized.

## Visual fidelity: precise trade-off

The visual DOCX uses the PDF's full MediaBox as the page-sized artwork and sets the Word page size from that full sheet (including page rotation), not from a cropped box or rounded raster pixels. This retains the original outer edge padding and whitespace on every side. Positioned OCR text boxes are overlaid at page-relative coordinates. Cleanup follows connected text pixels out through antialiased edges so old glyphs do not remain as shadows, while disconnected marks and artwork inside the same line area are retained where possible. Seals, handwriting, faint marks, logos, stamps, and other raster details remain in the page image unless they are themselves recognized as editable body/date text. OCR confidence, source quality, font inference, and Word's layout engine still affect results, so review the output. A PDF does not encode semantic Word margin settings; the visible page-edge padding is retained in the artwork, not recreated as editable margin controls.

For an original scanned PDF, **Make PDF searchable** is the closest match: it keeps the PDF's page artwork and adds an invisible recognized text layer. A visual DOCX keeps rendered page artwork in a Word container, not the original vector instructions (300 DPI in the current Render Free configuration). PDF-to-PNG is lossless at its chosen 200-DPI render; zooming beyond that can reveal raster pixels. OCR is recognition and may need proofreading.

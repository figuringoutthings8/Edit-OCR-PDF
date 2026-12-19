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

`POST /api/convert` takes multipart fields `file`, `target`, and optional `dpi`, `language`, and `ocr`. Supported targets are `pdf`, `docx`, `txt`, `jpg`, `png`, `searchable-pdf`, and `visual-docx`. The web UI maps its conversion tools to these targets. Multipage PDF → image conversions return a ZIP. `/api/capabilities` reports the configured language models and upload limit. `X-API-Key` is checked when `PAPERFLOW_API_KEY` is set.

- DOC/DOCX/ODT/RTF/PPT/PPTX/ODS/XLS/XLSX/CSV → PDF/TXT/DOCX uses the locally installed LibreOffice modules.
- PDF → PNG/JPG uses local Poppler; editable PDF → DOCX uses `pdf2docx` reconstruction; PDF → TXT uses `pdftotext`.
- PDF → **visual DOCX** renders every page to a 300-DPI lossless PNG, places each image on its own Word page, and appends an editable OCR transcript after the image pages. The visible pages preserve stamps, logos, colors, handwriting, and layout as rendered; the transcript is separate so edits cannot shift the original artwork. This mode requires the self-hosted engine.
- Scanned PDF → searchable PDF uses local OCRmyPDF/Tesseract. Image → TXT uses local Tesseract; image → PDF embeds the image locally.

## Fidelity: what the self-hosted stack can and cannot promise

This removes dependence on **conversion API providers**, but not on the existence of format engines: Paperflow runs open-source engines that implement the formats. LibreOffice is not Microsoft Word, so fonts, pagination, and complex Office features can still render differently. Install fonts you are licensed to use in the backend image if you need them; the included Carlito/Caladea fonts are common metric-compatible substitutes, not a claim of perfect Microsoft Office equivalence. PDF → DOCX is a reconstruction and can reflow. OCR recognizes words; it cannot recover the editable source layout.

For a strict visual-copy workflow, render with a pinned, known renderer and font set, export lossless raster pages at a declared DPI, and compare output/reference pages with a pixel-difference check. That can make the *flattened artwork* match at that resolution, but it sacrifices true text/vector editing and is not identical at arbitrary zoom. Paperflow's PDF → PNG tool uses a lossless 200-DPI raster render; the visual-DOCX option uses 300-DPI rendered pages and adds editable transcript pages separately; image pages in an OCR'd PDF retain the original artwork with a recognized text layer. No app can guarantee both arbitrary cross-format pixel identity and full semantic editability because reflowable documents and fixed-layout pages encode different things.

## Host the complete app on Cloudflare (no local server)

Use **Cloudflare Workers with Static Assets + Containers**, rather than Pages alone. The Worker serves the built frontend from `dist/`, and sends `/api/*` requests to the FastAPI/LibreOffice/Tesseract container. The Worker and container share one origin, so the app does not need a third-party conversion API or cross-origin setup. This repository includes `wrangler.jsonc`, `cloudflare/worker.ts`, and the container image wiring for that deployment.

1. In Cloudflare, use a **Workers Paid** account/plan with **Containers** enabled. Containers are not included in the Free tier; the container resources are billed based on active use and provisioned instance size. The configured `standard-2` instance is 1 vCPU, 6 GiB memory, and 12 GB disk. Check current regional pricing and limits before enabling production traffic: [Containers pricing](https://developers.cloudflare.com/containers/platform/pricing/) and [instance limits](https://developers.cloudflare.com/containers/platform/limits/).
2. In **Workers & Pages → Create application**, connect this GitHub repository to **Workers Builds**. For the first deployment, set the Worker's **production branch** to `arena/cec30715-edit-ocr-pdf`; alternatively, merge this branch to `main` first and select `main`. Set the **Build command** to `npm ci && npm run build && npm run check:cloudflare` and the **Deploy command** to `npm run deploy:cloudflare`. Use a production build for Containers; Cloudflare preview builds may upload Worker code without rolling out the container image.
3. In the Worker's **Settings → Variables and Secrets**, add a secret named `PAPERFLOW_API_KEY` with a long random value. Do not put it in Git or a build variable. In the live app, open **Engine**, enter that same key, run **Test connection**, and choose **Use my server**. The key is stored only in the current browser tab's session storage.
4. Connect a custom domain or use the Worker `workers.dev` address shown by Cloudflare. Static files and OCR model assets are included in the deployment. The first conversion can take longer while Cloudflare starts the container; subsequent requests reuse it, and it can sleep after inactivity.

Workers Builds runs the build/deploy commands in Cloudflare's build environment and can build the configured Docker image there; you do **not** need to keep your own computer or Docker daemon running for the hosted site. See Cloudflare's [Workers Builds setup](https://developers.cloudflare.com/workers/ci-cd/builds/) and [Container deployment guide](https://developers.cloudflare.com/containers/guides/deploy/). Uploads are capped at 80 MB in the UI, below Cloudflare's documented 100 MiB per-request Container forwarding limit ([Cloudflare limits](https://developers.cloudflare.com/containers/platform/limits/)). You can lower the UI/server caps or choose a smaller instance to control resource usage.

### GitHub Pages alternative

Pages can host only the static browser engine; it cannot run this conversion container. You could host the UI on Pages and point it to a Worker API, but that requires cross-origin configuration and adds complexity. For the simplest Cloudflare deployment, use the included single-origin Worker static-assets setup above.

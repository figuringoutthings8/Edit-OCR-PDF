FROM python:3.11-slim-trixie
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer libreoffice-calc libreoffice-impress \
    poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-spa \
    tesseract-ocr-fra tesseract-ocr-deu tesseract-ocr-osd \
    fonts-liberation fonts-crosextra-carlito fonts-crosextra-caladea fonts-noto-core \
    ghostscript qpdf libgl1 libgomp1 \
    && rm -rf /var/lib/apt/lists/*
RUN dpkg --compare-versions "$(gs --version)" ge "10.02.1"

WORKDIR /srv/paperflow
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app.py ./app.py
COPY backend/faithful_docx.py ./faithful_docx.py
RUN useradd --create-home --uid 10001 paperflow && chown -R paperflow:paperflow /srv/paperflow
USER paperflow
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image as PILImage

import app as converter

client = TestClient(converter.app)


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

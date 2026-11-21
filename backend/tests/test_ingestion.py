from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.mark.parametrize(("data", "status"), [(b"", 422), (b"not a PDF", 415)])
def test_invalid_upload_is_rejected_before_connecting_to_storage(data, status):
    with TestClient(app) as client:
        response = client.post("/api/documents", files={"file": ("sample.pdf", data)})

    assert response.status_code == status


def test_unconfigured_document_services_return_service_unavailable(monkeypatch):
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    with TestClient(app) as client:
        response = client.get(f"/api/documents/{uuid4()}")

    assert response.status_code == 503

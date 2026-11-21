from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ingestion import get_document_store
from main import app


@pytest.mark.parametrize(("data", "status"), [(b"", 422), (b"not a PDF", 415)])
def test_invalid_upload_is_rejected_before_connecting_to_storage(data, status):
    with TestClient(app) as client:
        response = client.post("/api/documents", files={"file": ("sample.pdf", data)})

    assert response.status_code == status


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/documents", None),
        ("GET", f"/api/documents/{uuid4()}", None),
        ("POST", f"/api/documents/{uuid4()}/replay", {"failure_token": str(uuid4())}),
    ],
)
def test_unconfigured_document_services_return_service_unavailable(
    monkeypatch, method, path, body
):
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    get_document_store.cache_clear()
    with TestClient(app) as client:
        response = client.request(method, path, json=body)

    assert response.status_code == 503
    assert response.json() == {"detail": "Document services are unavailable."}
    if path == "/api/documents":
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "query", ["limit=0", "limit=101", "limit=no", "cursor=bad", "cursor="]
)
def test_collection_rejects_invalid_pagination(query):
    with TestClient(app) as client:
        response = client.get(f"/api/documents?{query}")

    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "body", [{}, {"failure_token": "bad"}, {"failure_token": None}]
)
def test_replay_requires_a_valid_failure_token(body):
    with TestClient(app) as client:
        response = client.post(f"/api/documents/{uuid4()}/replay", json=body)

    assert response.status_code == 422

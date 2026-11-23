from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ingestion import get_document_store
from main import app


@pytest.mark.parametrize("origin", ["http://outside.invalid", "null"])
def test_foreign_origins_cannot_delete_documents(origin):
    with TestClient(app) as client:
        response = client.delete(
            f"/api/documents/{uuid4()}", headers={"Origin": origin}
        )

    assert response.status_code == 403
    assert response.json() == {"detail": "Document deletion requires the same origin."}


def test_deletion_status_rejects_invalid_id_without_caching():
    with TestClient(app) as client:
        response = client.get("/api/documents/bad-id/deletion")

    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"


def test_openapi_requires_only_the_pending_deletion_status():
    schema = app.openapi()
    statuses = schema["paths"]["/api/documents/{document_id}/deletion"]["get"][
        "responses"
    ]
    reference = statuses["200"]["content"]["application/json"]["schema"]["$ref"]
    model = schema["components"]["schemas"][reference.rsplit("/", 1)[-1]]
    assert model["additionalProperties"] is False
    assert model["required"] == ["status"]
    assert set(model["properties"]) == {"status"}
    assert model["properties"]["status"]["const"] == "pending"


def test_deletion_status_handles_unavailable_database_without_caching(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "deletion-status-test")
    monkeypatch.setenv("POSTGRES_HOST", "127.0.0.1")
    monkeypatch.setenv("POSTGRES_PORT", "1")
    get_document_store.cache_clear()
    try:
        with TestClient(app) as client:
            response = client.get(f"/api/documents/{uuid4()}/deletion")
    finally:
        get_document_store.cache_clear()

    assert response.status_code == 503
    assert response.json() == {"detail": "Document services are unavailable."}
    assert response.headers["cache-control"] == "no-store"

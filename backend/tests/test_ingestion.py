from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from document_models import (
    UploadAttemptAbsent,
    UploadAttemptAccepted,
    UploadAttemptPending,
)
from document_settings import DocumentSettings
from document_store import UploadClosed, UploadConflict
from ingestion import create_ingestion_router, get_document_store
from main import app


def test_upload_limits_report_the_configured_size_and_page_limits():
    settings = DocumentSettings(limits={"max_upload_bytes": 32, "max_pages": 500})
    app = FastAPI()
    app.include_router(create_ingestion_router(settings))
    with TestClient(app) as client:
        limits = client.get("/api/documents/upload-limits")
        oversized = client.post(
            "/api/documents", files={"file": ("large.pdf", b"%PDF-" + b" " * 28)}
        )

    assert limits.status_code == 200
    assert limits.json() == settings.limits.model_dump()
    assert limits.headers["cache-control"] == "no-store"
    assert oversized.status_code == 413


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
        ("GET", f"/api/documents/uploads/{uuid4()}", None),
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
    if method == "GET" and path.startswith("/api/documents"):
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


def test_upload_id_must_be_a_uuid():
    with TestClient(app) as client:
        response = client.post(
            "/api/documents",
            files={"file": ("sample.pdf", b"%PDF-1.7")},
            data={"upload_id": "not-a-uuid"},
        )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (
            UploadConflict(),
            409,
            "This upload ID was already used for a different file.",
        ),
        (UploadClosed(), 410, "This upload attempt was deleted."),
    ],
)
def test_upload_id_rejections_are_reported_separately(
    monkeypatch, error, status, detail
):
    class Store:
        def reserve_upload(self, *args, **kwargs):
            raise error

    monkeypatch.setattr("ingestion.get_document_store", lambda: Store())
    monkeypatch.setattr("ingestion.get_document_storage", lambda: object())
    with TestClient(app) as client:
        response = client.post(
            "/api/documents",
            files={"file": ("sample.pdf", b"%PDF-1.7")},
            data={"upload_id": str(uuid4())},
        )

    assert response.status_code == status
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize(
    "attempt",
    [
        UploadAttemptPending(status="pending"),
        UploadAttemptAccepted(
            status="accepted",
            document_id=uuid4(),
        ),
        UploadAttemptAbsent(status="absent"),
    ],
)
def test_upload_status_reports_pending_accepted_and_absent(monkeypatch, attempt):
    upload_id = uuid4()

    class Store:
        def upload_status(self, value):
            assert value == upload_id
            return attempt

    monkeypatch.setattr("ingestion.get_document_store", lambda: Store())
    with TestClient(app) as client:
        response = client.get(f"/api/documents/uploads/{upload_id}")

    assert response.status_code == 200
    assert response.json() == attempt.model_dump(mode="json")
    assert response.headers["cache-control"] == "no-store"


def test_upload_status_rejects_an_invalid_id_without_caching():
    with TestClient(app) as client:
        response = client.get("/api/documents/uploads/not-a-uuid")

    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"

import logging
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    AGGREGATION_TEMPORALITY_CUMULATIVE,
)
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from pydantic import ValidationError
from requests import Response, Session

from document_lifecycle import DocumentTransition, LifecycleEvent, LifecycleService
from document_metrics import DocumentMetrics, MetricsSettings, open_document_metrics
from document_models import DocumentSummary, ProcessingStatus
from document_storage import DocumentStorageError
from document_store import UploadReservation
from main import app


def _metrics(reader):
    data = reader.get_metrics_data()
    return {
        metric.name: metric.data
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }


def test_upload_records_only_handler_outcomes(monkeypatch):
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])

    @contextmanager
    def open_metrics(*args):
        yield DocumentMetrics(provider.get_meter("test"))

    class Store:
        def reserve_upload(self, document_id, filename, byte_size, **kwargs):
            self.summary = DocumentSummary(
                document_id=document_id,
                filename=filename,
                byte_size=byte_size,
                status=ProcessingStatus.PENDING,
                attempts=0,
                page_count=None,
                error_code=None,
            )
            return UploadReservation(document_id)

        def confirm_upload(self, document_id):
            return self.summary

    class Storage:
        def save(self, document_id, data):
            if data == b"%PDF-unavailable":
                raise DocumentStorageError("private storage detail")

    store = Store()
    monkeypatch.setattr("main.open_document_metrics", open_metrics)
    monkeypatch.setattr("ingestion.get_document_store", lambda: store)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setattr("ingestion.get_document_storage", Storage)

    try:
        with TestClient(app) as client:
            assert client.post("/api/documents").status_code == 422
            for data, status in (
                (b"%PDF-accepted", 202),
                (b"invalid", 415),
                (b"%PDF-unavailable", 503),
            ):
                response = client.post(
                    "/api/documents", files={"file": ("private.pdf", data)}
                )
                assert response.status_code == status

        histogram = _metrics(reader)["local_forge_upload_handler_duration"]
        assert {
            tuple(point.attributes.items()): point.count
            for point in histogram.data_points
        } == {
            (("outcome", "accepted"),): 1,
            (("outcome", "rejected"),): 1,
            (("outcome", "unavailable"),): 1,
        }
    finally:
        provider.shutdown()


def test_extraction_records_terminal_duration_and_scheduled_retries():
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    metrics = DocumentMetrics(provider.get_meter("test"))
    requested_at = datetime(2026, 1, 1, tzinfo=UTC)
    document_id, dispatch_id = uuid4(), uuid4()

    def record(event, seconds, **fields):
        metrics.observe_transition(
            DocumentTransition(
                event,
                requested_at + timedelta(seconds=seconds),
                document_id,
                dispatch_id,
                **fields,
            )
        )

    try:
        record(LifecycleEvent.EXTRACTION_CLAIMED, 1)
        record(LifecycleEvent.EXTRACTION_RETRY_SCHEDULED, 2, next_dispatch_id=uuid4())
        record(
            LifecycleEvent.EXTRACTION_FINISHED,
            10,
            outcome=ProcessingStatus.FAILED,
            extraction_requested_at=requested_at,
        )
        record(LifecycleEvent.EXTRACTION_REPLAY_ACCEPTED, 20, next_dispatch_id=uuid4())
        record(
            LifecycleEvent.EXTRACTION_FINISHED,
            24,
            outcome=ProcessingStatus.COMPLETED,
            extraction_requested_at=requested_at + timedelta(seconds=20),
        )
        record(
            LifecycleEvent.EXTRACTION_FINISHED,
            25,
            outcome=ProcessingStatus.COMPLETED,
        )

        observations = _metrics(reader)
        assert {
            tuple(point.attributes.items()): (point.count, point.sum)
            for point in observations["local_forge_extraction_duration"].data_points
        } == {
            (("outcome", "failed"),): (1, 10),
            (("outcome", "completed"),): (1, 4),
        }
        assert {
            tuple(point.attributes.items()): point.value
            for point in observations["local_forge_extraction_retries"].data_points
        } == {(("kind", "automatic"),): 1, (("kind", "replay"),): 1}
    finally:
        provider.shutdown()


def test_otlp_exports_cumulative_samples_with_only_process_identity(monkeypatch):
    endpoint = "http://127.0.0.1:9090/api/v1/otlp/v1/metrics"
    requests = []
    monkeypatch.setenv("LOCAL_FORGE_OTLP_METRICS_ENDPOINT", endpoint)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_METRICS_COMPRESSION", "none")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE", "DELTA")
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "secret=private-credential")

    def capture_request(self, *, method, url, headers, data, timeout, allow_redirects):
        requests.append(
            (method, url, timeout, ExportMetricsServiceRequest.FromString(data))
        )
        result = Response()
        result.status_code = 200
        return result

    monkeypatch.setattr(Session, "request", capture_request)
    settings = MetricsSettings()
    services = (LifecycleService.API, LifecycleService.WORKER, LifecycleService.WORKER)
    for service in services:
        with open_document_metrics(service, settings) as metrics:
            assert metrics is not None
            metrics.record_upload("accepted", 0.05)
            metrics.observe_transition(
                DocumentTransition(
                    LifecycleEvent.EXTRACTION_REPLAY_ACCEPTED,
                    datetime.now(UTC),
                    uuid4(),
                    uuid4(),
                )
            )

    assert len(requests) == len(services)
    service_names = []
    instance_ids = set()
    for method, url, timeout, exported in requests:
        assert (method, url) == ("POST", endpoint)
        assert 0 < timeout <= 2
        (resource,) = exported.resource_metrics
        attributes = {
            item.key: item.value.string_value for item in resource.resource.attributes
        }
        assert set(attributes) == {"service.name", "service.instance.id"}
        service_names.append(attributes["service.name"])
        instance_ids.add(UUID(attributes["service.instance.id"]))

        (scope,) = resource.scope_metrics
        metrics_by_name = {metric.name: metric for metric in scope.metrics}
        duration = metrics_by_name["local_forge_upload_handler_duration"]
        assert duration.unit == "s"
        assert (
            duration.histogram.aggregation_temporality
            == AGGREGATION_TEMPORALITY_CUMULATIVE
        )
        retry = metrics_by_name["local_forge_extraction_retries"]
        assert retry.sum.aggregation_temporality == AGGREGATION_TEMPORALITY_CUMULATIVE
    assert service_names == [
        "local-forge-api",
        "local-forge-extraction-worker",
        "local-forge-extraction-worker",
    ]
    assert len(instance_ids) == len(services)


@pytest.mark.parametrize("failure", ["receiver", "transport"])
def test_failed_otlp_export_logs_fixed_diagnostic(monkeypatch, caplog, failure):
    sentinel = "sensitive-otlp-value"
    monkeypatch.setenv(
        "LOCAL_FORGE_OTLP_METRICS_ENDPOINT",
        f"http://127.0.0.1:9090/v1/metrics?secret={sentinel}",
    )

    def fail_request(self, **kwargs):
        if failure == "transport":
            raise ValueError(sentinel)
        response = Response()
        response.status_code = 400
        response.reason = sentinel
        response._content = sentinel.encode()
        return response

    monkeypatch.setattr(Session, "request", fail_request)
    with caplog.at_level(logging.WARNING):
        with open_document_metrics(LifecycleService.API, MetricsSettings()) as metrics:
            assert metrics is not None
            metrics.record_upload("accepted", 0.05)

    assert sentinel not in caplog.text
    assert "OTLP metrics export unavailable." in caplog.messages


def test_invalid_metrics_endpoint_hides_configured_value(monkeypatch):
    sentinel = "sensitive-otlp-value"
    monkeypatch.setenv("LOCAL_FORGE_OTLP_METRICS_ENDPOINT", f"invalid {sentinel}")

    with pytest.raises(ValidationError) as error:
        MetricsSettings()

    assert "otlp_metrics_endpoint" in str(error.value)
    assert sentinel not in str(error.value)

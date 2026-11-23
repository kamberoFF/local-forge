from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Literal
from uuid import uuid4

from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.metrics import Meter
from opentelemetry.sdk.metrics import (
    AlwaysOffExemplarFilter,
    Counter,
    Histogram,
    MeterProvider,
)
from opentelemetry.sdk.metrics.export import (
    AggregationTemporality,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.metrics.view import ExplicitBucketHistogramAggregation
from opentelemetry.sdk.resources import Resource
from pydantic import Field, HttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict

from document_lifecycle import DocumentTransition, LifecycleEvent, LifecycleService

_UPLOAD_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)
_EXTRACTION_BUCKETS = (0.1, 0.25, 0.5, 1, 2, 4, 8, 15, 30, 60, 120, 300, 900)
_EXPORT_TIMEOUT_SECONDS = 2
_SERVICE_NAMES = {
    LifecycleService.API: "local-forge-api",
    LifecycleService.WORKER: "local-forge-extraction-worker",
}

UploadOutcome = Literal["accepted", "rejected", "unavailable"]


class MetricsSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOCAL_FORGE_")

    otlp_metrics_endpoint: HttpUrl | None = None
    metrics_export_interval_seconds: Annotated[
        float, Field(gt=0, allow_inf_nan=False)
    ] = 5


class DocumentMetrics:
    def __init__(self, meter: Meter) -> None:
        self.meter = meter
        self._upload_duration = meter.create_histogram(
            "local_forge_upload_handler_duration",
            unit="s",
            explicit_bucket_boundaries_advisory=_UPLOAD_BUCKETS,
        )
        self._extraction_duration = meter.create_histogram(
            "local_forge_extraction_duration",
            unit="s",
            explicit_bucket_boundaries_advisory=_EXTRACTION_BUCKETS,
        )
        self._retries = meter.create_counter("local_forge_extraction_retries")

    def record_upload(self, outcome: UploadOutcome, elapsed_seconds: float) -> None:
        self._upload_duration.record(elapsed_seconds, {"outcome": outcome})

    def observe_transition(self, transition: DocumentTransition) -> None:
        if transition.event == LifecycleEvent.EXTRACTION_RETRY_SCHEDULED:
            self._retries.add(1, {"kind": "automatic"})
        elif transition.event == LifecycleEvent.EXTRACTION_REPLAY_ACCEPTED:
            self._retries.add(1, {"kind": "replay"})
        elif (
            transition.event == LifecycleEvent.EXTRACTION_FINISHED
            and transition.outcome is not None
            and transition.extraction_requested_at is not None
        ):
            duration = transition.occurred_at - transition.extraction_requested_at
            self._extraction_duration.record(
                max(0, duration.total_seconds()), {"outcome": transition.outcome.value}
            )


@contextmanager
def open_document_metrics(
    service: LifecycleService, settings: MetricsSettings
) -> Iterator[DocumentMetrics | None]:
    if settings.otlp_metrics_endpoint is None:
        yield None
        return

    exporter = OTLPMetricExporter(
        endpoint=str(settings.otlp_metrics_endpoint),
        timeout=_EXPORT_TIMEOUT_SECONDS,
        preferred_temporality={
            Counter: AggregationTemporality.CUMULATIVE,
            Histogram: AggregationTemporality.CUMULATIVE,
        },
        preferred_aggregation={Histogram: ExplicitBucketHistogramAggregation()},
    )
    reader = PeriodicExportingMetricReader(
        exporter,
        export_interval_millis=settings.metrics_export_interval_seconds * 1000,
        export_timeout_millis=_EXPORT_TIMEOUT_SECONDS * 1000,
    )
    provider = MeterProvider(
        metric_readers=[reader],
        resource=Resource(
            {
                "service.name": _SERVICE_NAMES[service],
                "service.instance.id": str(uuid4()),
            }
        ),
        exemplar_filter=AlwaysOffExemplarFilter(),
        shutdown_on_exit=False,
    )
    try:
        yield DocumentMetrics(provider.get_meter("local_forge.documents"))
    finally:
        provider.shutdown(timeout_millis=5000)

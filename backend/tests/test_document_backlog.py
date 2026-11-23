from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from sqlalchemy.exc import OperationalError

from document_backlog import BacklogObserver, BacklogSnapshot


def _metrics(reader):
    data = reader.get_metrics_data()
    if data is None:
        return {}
    return {
        metric.name: metric.data
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }


def test_successful_empty_backlog_exports_all_four_states():
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    observer = BacklogObserver(
        provider.get_meter("test"),
        lambda: BacklogSnapshot(1_790_000_000.0, 0, 0, 0, 0),
        sample_interval_seconds=10,
    )
    try:
        observer.sample()
        metrics = _metrics(reader)
        assert {
            point.attributes["state"]: point.value
            for point in metrics["local_forge_extraction_backlog"].data_points
        } == {
            "awaiting_upload_confirmation": 0,
            "pending_extraction": 0,
            "claimed_extraction": 0,
            "awaiting_failure_notification": 0,
        }
        (timestamp,) = metrics[
            "local_forge_extraction_backlog_last_success_timestamp"
        ].data_points
        assert timestamp.value == 1_790_000_000.0
        assert timestamp.attributes == {}
    finally:
        provider.shutdown()


def test_backlog_expires_during_outage_and_returns_after_recovery(monkeypatch):
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    elapsed = 0.0

    def unavailable():
        return OperationalError("", {}, Exception("private connection details"))

    snapshots = iter(
        (
            unavailable(),
            BacklogSnapshot(1_790_000_000.0, 4, 8, 3, 2),
            unavailable(),
            BacklogSnapshot(1_790_000_030.0, 2, 1, 0, 0),
        )
    )

    def fetch_snapshot():
        snapshot = next(snapshots)
        if isinstance(snapshot, Exception):
            raise snapshot
        return snapshot

    monkeypatch.setattr("document_backlog.monotonic", lambda: elapsed)
    observer = BacklogObserver(provider.get_meter("test"), fetch_snapshot, 10)

    try:
        observer.sample()
        assert _metrics(reader) == {}

        observer.sample()
        fresh = _metrics(reader)
        assert {
            point.attributes["state"]: point.value
            for point in fresh["local_forge_extraction_backlog"].data_points
        } == {
            "awaiting_upload_confirmation": 4,
            "pending_extraction": 8,
            "claimed_extraction": 3,
            "awaiting_failure_notification": 2,
        }

        elapsed = 19
        observer.sample()
        assert _metrics(reader)["local_forge_extraction_backlog"].data_points

        elapsed = 20
        stale = _metrics(reader)
        assert "local_forge_extraction_backlog" not in stale
        (previous_success,) = stale[
            "local_forge_extraction_backlog_last_success_timestamp"
        ].data_points
        assert previous_success.value == 1_790_000_000.0

        elapsed = 30
        observer.sample()
        recovered = _metrics(reader)
        assert {
            point.attributes["state"]: point.value
            for point in recovered["local_forge_extraction_backlog"].data_points
        } == {
            "awaiting_upload_confirmation": 2,
            "pending_extraction": 1,
            "claimed_extraction": 0,
            "awaiting_failure_notification": 0,
        }
        (latest_success,) = recovered[
            "local_forge_extraction_backlog_last_success_timestamp"
        ].data_points
        assert latest_success.value == 1_790_000_030.0
    finally:
        provider.shutdown()

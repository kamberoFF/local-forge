from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic
from typing import Annotated, NamedTuple

from opentelemetry.metrics import CallbackOptions, Meter, Observation
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from document_settings import DatabaseSettings

_CONNECT_TIMEOUT_SECONDS = 2
_STATEMENT_TIMEOUT_MS = 2000


class BacklogSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOCAL_FORGE_")

    backlog_observer_enabled: bool = False
    backlog_sample_interval_seconds: Annotated[
        float, Field(gt=0, allow_inf_nan=False)
    ] = 10


BACKLOG_QUERY = """
SELECT
    EXTRACT(EPOCH FROM statement_timestamp())::double precision AS sampled_at,
    COUNT(*) FILTER (
        WHERE status = 'pending' AND upload_check_at IS NOT NULL
    ) AS awaiting_upload_confirmation,
    COUNT(*) FILTER (
        WHERE status = 'pending' AND upload_check_at IS NULL
    ) AS pending_extraction,
    COUNT(*) FILTER (WHERE status = 'processing') AS claimed_extraction,
    COUNT(*) FILTER (
        WHERE status = 'failed' AND dispatch_at IS NOT NULL
    ) AS awaiting_failure_notification
FROM documents
WHERE status IN ('pending', 'processing')
   OR (status = 'failed' AND dispatch_at IS NOT NULL)
"""


class BacklogSnapshot(NamedTuple):
    sampled_at: float
    awaiting_upload_confirmation: int
    pending_extraction: int
    claimed_extraction: int
    awaiting_failure_notification: int


class BacklogObserver:
    def __init__(
        self,
        meter: Meter,
        fetch_snapshot: Callable[[], BacklogSnapshot],
        sample_interval_seconds: float,
    ) -> None:
        self._fetch_snapshot = fetch_snapshot
        self._freshness_seconds = sample_interval_seconds * 2
        self._latest: tuple[BacklogSnapshot, float] | None = None
        meter.create_observable_gauge(
            "local_forge_extraction_backlog", callbacks=[self._counts]
        )
        meter.create_observable_gauge(
            "local_forge_extraction_backlog_last_success_timestamp",
            callbacks=[self._last_success],
            unit="s",
        )

    def sample(self) -> None:
        try:
            snapshot = self._fetch_snapshot()
        except SQLAlchemyError:
            return
        self._latest = (snapshot, monotonic() + self._freshness_seconds)

    def _counts(self, _: CallbackOptions) -> tuple[Observation, ...]:
        latest = self._latest
        if latest is None:
            return ()
        snapshot, fresh_until = latest
        if monotonic() >= fresh_until:
            return ()
        return (
            Observation(
                snapshot.awaiting_upload_confirmation,
                {"state": "awaiting_upload_confirmation"},
            ),
            Observation(snapshot.pending_extraction, {"state": "pending_extraction"}),
            Observation(snapshot.claimed_extraction, {"state": "claimed_extraction"}),
            Observation(
                snapshot.awaiting_failure_notification,
                {"state": "awaiting_failure_notification"},
            ),
        )

    def _last_success(self, _: CallbackOptions) -> tuple[Observation, ...]:
        latest = self._latest
        return () if latest is None else (Observation(latest[0].sampled_at),)


@contextmanager
def open_backlog_observer(meter: Meter, settings: BacklogSettings) -> Iterator[None]:
    if not settings.backlog_observer_enabled:
        yield
        return

    engine = create_engine(
        DatabaseSettings().database_url,
        poolclass=NullPool,
        connect_args={
            "connect_timeout": _CONNECT_TIMEOUT_SECONDS,
            "options": (
                "-c default_transaction_read_only=on "
                f"-c statement_timeout={_STATEMENT_TIMEOUT_MS}"
            ),
        },
    )

    def fetch_snapshot() -> BacklogSnapshot:
        with engine.connect() as connection:
            return BacklogSnapshot(*connection.execute(text(BACKLOG_QUERY)).one())

    interval = settings.backlog_sample_interval_seconds
    observer = BacklogObserver(meter, fetch_snapshot, interval)
    stopping = Event()

    def poll() -> None:
        while not stopping.is_set():
            observer.sample()
            stopping.wait(interval)

    thread = Thread(target=poll, name="extraction-backlog", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopping.set()
        thread.join(timeout=_CONNECT_TIMEOUT_SECONDS + _STATEMENT_TIMEOUT_MS / 1000)
        engine.dispose()

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from threading import Lock
from typing import Literal
from uuid import UUID

from document_models import PdfErrorCode, ProcessingError, ProcessingStatus


class LifecycleEvent(StrEnum):
    UPLOAD_RESERVED = "upload_reserved"
    UPLOAD_CONFIRMED = "upload_confirmed"
    EXTRACTION_CLAIMED = "extraction_claimed"
    EXTRACTION_RETRY_SCHEDULED = "extraction_retry_scheduled"
    EXTRACTION_FINISHED = "extraction_finished"
    FAILURE_NOTIFICATION_CONFIRMED = "failure_notification_confirmed"
    EXTRACTION_REPLAY_ACCEPTED = "extraction_replay_accepted"


class LifecycleService(StrEnum):
    API = "api"
    WORKER = "extraction_worker"


@dataclass(frozen=True)
class DocumentTransition:
    event: LifecycleEvent
    occurred_at: datetime
    document_id: UUID
    dispatch_id: UUID
    attempt: int | None = None
    next_dispatch_id: UUID | None = None
    error_code: PdfErrorCode | ProcessingError | None = None
    outcome: Literal[ProcessingStatus.COMPLETED, ProcessingStatus.FAILED] | None = None
    extraction_requested_at: datetime | None = None


_log_lock = Lock()


class DocumentLifecycle:
    def __init__(
        self,
        service: LifecycleService,
        *,
        observe_transition: Callable[[DocumentTransition], None] | None = None,
    ) -> None:
        self._service = service
        self._observe_transition = observe_transition

    def report(self, transition: DocumentTransition) -> None:
        fields = {
            "document_id": str(transition.document_id),
            "dispatch_id": str(transition.dispatch_id),
            "attempt": transition.attempt,
            "next_dispatch_id": (
                str(transition.next_dispatch_id)
                if transition.next_dispatch_id
                else None
            ),
            "error_code": transition.error_code,
            "outcome": transition.outcome,
        }
        self._write(transition.event, transition.occurred_at, fields)
        if self._observe_transition is not None:
            try:
                self._observe_transition(transition)
            except Exception:
                self._write("transition_observer_unavailable", datetime.now(UTC), {})

    def upload_unavailable(self, document_id: UUID) -> None:
        self._write(
            "upload_unavailable",
            datetime.now(UTC),
            {"document_id": str(document_id), "error_code": "upload_unavailable"},
        )

    def deletion_accepted(self, document_id: UUID) -> None:
        self._write(
            "deletion_accepted",
            datetime.now(UTC),
            {"document_id": str(document_id)},
        )

    def chat_failed(
        self,
        mode: Literal["pdfs", "general"],
        stage: Literal["resolution", "retrieval", "generation"],
    ) -> None:
        self._write("chat_failed", datetime.now(UTC), {"mode": mode, "stage": stage})

    def original_cleanup_failed(self, document_id: UUID, attempt: int) -> None:
        self._write(
            "original_cleanup_failed",
            datetime.now(UTC),
            {
                "document_id": str(document_id),
                "attempt": attempt,
                "error_code": "storage_unavailable",
            },
        )

    def original_cleanup_completed(self, document_id: UUID, attempt: int) -> None:
        self._write(
            "original_cleanup_completed",
            datetime.now(UTC),
            {"document_id": str(document_id), "attempt": attempt},
        )

    def invalid_job_message(self) -> None:
        self._write(
            "invalid_job_message",
            datetime.now(UTC),
            {"error_code": "invalid_job_message"},
        )

    def _write(
        self, event: str, timestamp: datetime, fields: dict[str, str | int | None]
    ) -> None:
        record = {
            "timestamp": timestamp.astimezone(UTC).isoformat(),
            "event": event,
            "service": self._service,
            **{name: value for name, value in fields.items() if value is not None},
        }
        try:
            with _log_lock:
                print(
                    json.dumps(record, separators=(",", ":")),
                    file=sys.stderr,
                    flush=True,
                )
        except OSError, ValueError:
            pass

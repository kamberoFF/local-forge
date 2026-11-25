"""Inspect, retry, and rebuild document indexes in PostgreSQL."""

import argparse
import json
import sys
from typing import Never
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from document_chunking import CHUNKING_REVISION
from document_index_schema import IndexJob, IndexStatus, StoredChunk
from document_models import ProcessingStatus
from document_schema import CONFIRMED_UPLOAD, StoredDocument
from document_settings import DatabaseSettings


class _IndexCommandError(Exception):
    pass


class _IndexArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. Use --help for command usage.\n")


def _summary(job: IndexJob) -> dict[str, str | int | None]:
    summary: dict[str, str | int | None] = {
        "document_id": str(job.document_id),
        "status": job.status,
        "attempts": job.attempts,
        "chunk_count": job.chunk_count,
    }
    if job.status == IndexStatus.FAILED:
        summary["error_code"] = job.error_code
        summary["failure_token"] = str(job.dispatch_id)
    return summary


def _get_job(session: Session, document_id: UUID, *, lock: bool = False) -> IndexJob:
    job = session.get(IndexJob, document_id, with_for_update=lock)
    if job is None:
        raise _IndexCommandError("No indexing job exists for this document.")
    return job


def _schedule(session: Session, job: IndexJob) -> None:
    job.dispatch_at = session.execute(select(func.clock_timestamp())).scalar_one()
    job.status = IndexStatus.PENDING
    job.attempts = 0
    job.dispatch_id = uuid4()


def _retry(session: Session, document_id: UUID, failure_token: UUID) -> IndexJob:
    job = _get_job(session, document_id, lock=True)
    if job.status != IndexStatus.FAILED:
        raise _IndexCommandError("Retry requires a failed indexing job.")
    if job.dispatch_id != failure_token:
        raise _IndexCommandError(
            "The failure token is stale. Run status to get the current token."
        )
    _schedule(session, job)
    job.error_code = None
    return job


def _rebuild(session: Session, document_id: UUID) -> IndexJob:
    # Match the parent-first lock order of index publication and cascading deletion.
    confirmed_document = session.scalar(
        select(StoredDocument.document_id)
        .where(
            StoredDocument.document_id == document_id,
            CONFIRMED_UPLOAD,
            StoredDocument.status == ProcessingStatus.COMPLETED,
        )
        .with_for_update()
    )
    if confirmed_document is None:
        raise _IndexCommandError("Rebuild requires a completed document.")

    job = _get_job(session, document_id, lock=True)
    if job.status == IndexStatus.FAILED:
        raise _IndexCommandError(
            "Run status and retry to resume a failed indexing job."
        )
    if job.chunking_revision is None or job.chunking_revision >= CHUNKING_REVISION:
        return job

    session.execute(delete(StoredChunk).where(StoredChunk.document_id == document_id))
    _schedule(session, job)
    job.chunk_count = None
    job.embedding_model = None
    job.embedding_digest = None
    job.chunking_revision = None
    return job


def main() -> int:
    parser = _IndexArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="Show the current indexing job")
    status.add_argument("document_id", type=UUID, metavar="DOCUMENT_UUID")
    retry = commands.add_parser("retry", help="Schedule a failed indexing job")
    retry.add_argument("document_id", type=UUID, metavar="DOCUMENT_UUID")
    retry.add_argument(
        "--failure-token", required=True, type=UUID, metavar="FAILURE_TOKEN_UUID"
    )
    rebuild = commands.add_parser("rebuild", help="Rebuild an older document index")
    rebuild.add_argument("document_id", type=UUID, metavar="DOCUMENT_UUID")
    arguments = parser.parse_args()

    try:
        engine = create_engine(
            DatabaseSettings().database_url,
            connect_args={
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c lock_timeout=3000",
            },
            hide_parameters=True,
        )
        try:
            with Session(engine) as session, session.begin():
                match arguments.command:
                    case "retry":
                        job = _retry(
                            session, arguments.document_id, arguments.failure_token
                        )
                    case "rebuild":
                        job = _rebuild(session, arguments.document_id)
                    case _:
                        job = _get_job(session, arguments.document_id)
                summary = _summary(job)
        finally:
            engine.dispose()
    except _IndexCommandError as error:
        print(error, file=sys.stderr)
        return 1
    except ValidationError:
        print("PostgreSQL settings are missing or invalid.", file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print("Could not access the indexing job in PostgreSQL.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Index command interrupted.", file=sys.stderr)
        return 130

    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

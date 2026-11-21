"""Inspect and retry document indexing jobs in PostgreSQL."""

import argparse
import json
import sys
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from document_index_schema import IndexJob, IndexStatus
from document_settings import DatabaseSettings


class _IndexCommandError(Exception):
    pass


def _parse_uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected a UUID") from None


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


def _get_job(
    session: Session, document_id: UUID, failure_token: UUID | None
) -> IndexJob:
    job = session.get(IndexJob, document_id, with_for_update=failure_token is not None)
    if job is None:
        raise _IndexCommandError("No indexing job exists for this document.")
    if failure_token is not None:
        if job.status != IndexStatus.FAILED:
            raise _IndexCommandError("Retry requires a failed indexing job.")
        if job.dispatch_id != failure_token:
            raise _IndexCommandError(
                "The failure token is stale. Run status to get the current token."
            )
        job.dispatch_at = session.execute(select(func.clock_timestamp())).scalar_one()
        job.status = IndexStatus.PENDING
        job.attempts = 0
        job.dispatch_id = uuid4()
        job.error_code = None
    return job


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    status = commands.add_parser("status", help="Show the current indexing job")
    status.add_argument("document_id", type=_parse_uuid)
    status.set_defaults(failure_token=None)
    retry = commands.add_parser("retry", help="Schedule a failed indexing job")
    retry.add_argument("document_id", type=_parse_uuid)
    retry.add_argument("--failure-token", required=True, type=_parse_uuid)
    arguments = parser.parse_args()

    try:
        engine = create_engine(DatabaseSettings().database_url, hide_parameters=True)
        try:
            with Session(engine) as session, session.begin():
                summary = _summary(
                    _get_job(session, arguments.document_id, arguments.failure_token)
                )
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

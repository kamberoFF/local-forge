import argparse
import json
import math
import statistics
import time
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from document_settings import IngestionSettings
from document_storage import DocumentStorage, DocumentStorageError

POLL_SECONDS = 0.1
SAMPLE_NAMES = (
    "Archive handbook.pdf",
    "Terrapin field guide.pdf",
    *(f"Field journal {number:02d}.pdf" for number in range(1, 38, 2)),
    "Field journal 50.pdf",
)
COUNTS = text(
    "SELECT (SELECT count(*) FROM documents WHERE document_id = :id), "
    "(SELECT count(*) FROM document_index_jobs WHERE document_id = :id), "
    "(SELECT count(*) FROM document_chunks WHERE document_id = :id), "
    "(SELECT count(*) FROM document_cleanup WHERE document_id = :id)"
)
ORIGINAL = text(
    "SELECT byte_size FROM documents WHERE document_id = :id AND upload_check_at IS NULL"
)
FIXTURE_COUNTS = text(
    "SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM document_chunks)"
)
TRIAL_ERRORS = (
    DocumentStorageError,
    SQLAlchemyError,
    httpx.HTTPError,
    ValueError,
    TimeoutError,
)


def verify_fixture(api: httpx.Client, engine: Engine) -> None:
    with engine.connect() as db:
        documents, chunks = db.execute(FIXTURE_COUNTS).one()
    if (documents, chunks) != (52, 10_000):
        raise ValueError(
            f"Expected 52 fixture documents and 10000 chunks, "
            f"found {documents} documents and {chunks} chunks."
        )
    warm = api.get("/api/documents")
    if warm.status_code != 200:
        raise ValueError(f"Collection warm-up returned HTTP {warm.status_code}.")


def failure_message(error: Exception) -> str:
    if isinstance(error, SQLAlchemyError):
        return f"{type(error).__name__}: Could not verify the PostgreSQL rows."
    if isinstance(error, httpx.HTTPError):
        return f"{type(error).__name__}: Could not reach the document API."
    return f"{type(error).__name__}: {error}"


def measure(api: httpx.Client, document_id: UUID) -> tuple[float, float, int]:
    path = f"/api/documents/{document_id}"
    started = time.perf_counter()
    accepted = api.delete(path)
    accepted_at = time.perf_counter()
    location = f"{path}/deletion"
    if accepted.status_code != 202 or accepted.headers.get("Location") != location:
        raise ValueError(f"Unexpected delete response {accepted.status_code}")
    deadline = accepted_at + 60
    polls = 0
    while time.perf_counter() < deadline:
        status = api.get(location)
        checked = time.perf_counter()
        polls += 1
        if status.headers.get("Cache-Control") != "no-store":
            raise ValueError("The cleanup status was cacheable")
        if status.status_code == 204:
            return (
                (accepted_at - started) * 1_000,
                (checked - accepted_at) * 1_000,
                polls,
            )
        if status.status_code != 200 or status.json() != {"status": "pending"}:
            raise ValueError(f"Unexpected cleanup response {status.status_code}")
        time.sleep(POLL_SECONDS)
    raise TimeoutError("Cleanup did not report completion after 60 seconds")


def summarize(samples: list[dict], key: str) -> dict:
    ordered = sorted(row[key] for row in samples if "failure" not in row)
    if not ordered:
        return {}
    return {
        "median": round(statistics.median(ordered), 3),
        "p95": ordered[math.ceil(len(ordered) * 0.95) - 1],
        "min": ordered[0],
        "max": ordered[-1],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--api", required=True)
    args = parser.parse_args()
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        targets = [
            (name, UUID(manifest[name]["id"]), manifest[name]["chunks"])
            for name in SAMPLE_NAMES
        ]
    except OSError, KeyError, TypeError, AttributeError, ValueError:
        parser.error(
            "Expected a readable retrieval fixture manifest with all sample documents."
        )

    settings = IngestionSettings()
    engine = create_engine(settings.database_url, hide_parameters=True)
    storage = DocumentStorage(settings)
    samples = []
    try:
        with httpx.Client(base_url=args.api, timeout=10) as api:
            fixture_failure = None
            try:
                verify_fixture(api, engine)
            except TRIAL_ERRORS as error:
                fixture_failure = failure_message(error)
            for name, document_id, chunks in targets:
                parameters = {"id": document_id}
                sample = {
                    "filename": name,
                    "document_id": str(document_id),
                    "chunks": chunks,
                }
                samples.append(sample)
                if fixture_failure is not None:
                    sample["failure"] = f"Fixture check failed. {fixture_failure}"
                    print(json.dumps(sample), flush=True)
                    continue

                try:
                    with engine.connect() as db:
                        counts = db.execute(COUNTS, parameters).one()
                        expected = (1, 1, chunks, 0)
                        if counts != expected:
                            raise ValueError(
                                f"Before deletion, expected row counts {expected}, "
                                f"found {counts}."
                            )
                        byte_size = db.execute(ORIGINAL, parameters).scalar_one()
                    if not storage.has_original(document_id, byte_size):
                        raise ValueError("Original PDF was missing before deletion.")
                    delete_ms, cleanup_ms, polls = measure(api, document_id)
                    with engine.connect() as db:
                        counts = db.execute(COUNTS, parameters).one()
                    if counts != (0, 0, 0, 0):
                        raise ValueError(
                            f"After deletion, expected no rows, found {counts}."
                        )
                    if storage.has_original(document_id, byte_size):
                        raise ValueError(
                            "Original PDF was still present after cleanup."
                        )
                    sample.update(
                        delete_ms=round(delete_ms, 3),
                        cleanup_ms=round(cleanup_ms, 3),
                        polls=polls,
                    )
                except TRIAL_ERRORS as error:
                    sample["failure"] = failure_message(error)
                print(json.dumps(sample), flush=True)
        result = {
            "poll_interval_ms": round(POLL_SECONDS * 1_000),
            "samples": samples,
            "failures": sum("failure" in sample for sample in samples),
            "delete_ms": summarize(samples, "delete_ms"),
            "cleanup_ms": summarize(samples, "cleanup_ms"),
        }
        args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {key: value for key, value in result.items() if key != "samples"}
            )
        )
        if result["failures"]:
            raise SystemExit(1)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()

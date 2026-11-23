import argparse
import json
import math
import statistics
import time
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import create_engine, text

from document_settings import IngestionSettings
from document_storage import DocumentStorage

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
    parser.add_argument("--api", default="http://127.0.0.1:18087")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    settings = IngestionSettings()
    engine = create_engine(settings.database_url, hide_parameters=True)
    storage = DocumentStorage(settings)
    samples = []
    try:
        with engine.connect() as db:
            assert (
                db.exec_driver_sql("SELECT count(*) FROM document_chunks").scalar_one()
                == 10_000
            )
            assert (
                db.exec_driver_sql("SELECT count(*) FROM documents").scalar_one() == 52
            )
        with httpx.Client(base_url=args.api, timeout=10) as api:
            warm = api.get("/api/documents")
            assert warm.status_code == 200
            for name in SAMPLE_NAMES:
                entry = manifest[name]
                document_id = UUID(entry["id"])
                chunks = entry["chunks"]
                parameters = {"id": document_id}
                sample = {
                    "filename": name,
                    "document_id": str(document_id),
                    "chunks": chunks,
                }
                samples.append(sample)
                try:
                    with engine.connect() as db:
                        assert db.execute(COUNTS, parameters).one() == (1, 1, chunks, 0)
                        byte_size = db.execute(ORIGINAL, parameters).scalar_one()
                    assert storage.has_original(document_id, byte_size)
                    delete_ms, cleanup_ms, polls = measure(api, document_id)
                    with engine.connect() as db:
                        assert db.execute(COUNTS, parameters).one() == (0, 0, 0, 0)
                    assert not storage.has_original(document_id, byte_size)
                    sample.update(
                        delete_ms=round(delete_ms, 3),
                        cleanup_ms=round(cleanup_ms, 3),
                        polls=polls,
                    )
                except (
                    AssertionError,
                    httpx.HTTPError,
                    ValueError,
                    TimeoutError,
                ) as error:
                    sample["failure"] = f"{type(error).__name__}: {error}"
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

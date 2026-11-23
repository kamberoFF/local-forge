import argparse
import asyncio
import json
import math
import os
import statistics
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from time import monotonic, sleep

import httpx
import pymupdf


def fixture(number: int, pages: int) -> bytes:
    with pymupdf.open() as pdf:
        for page_number in range(1, pages + 1):
            page = pdf.new_page()
            page.insert_text(
                (72, 72),
                f"Local Forge synthetic verification PDF {number}, page {page_number}.\n"
                "The operator verifies document ingestion, extraction, and status.",
            )
        return pdf.tobytes(no_new_id=True)


async def measure(base_url: str, concurrency: int, poll_seconds: float):
    documents = [
        (n, pages, fixture(n, pages)) for n, pages in enumerate([1, 25] * 15, 1)
    ]
    async with httpx.AsyncClient(base_url=base_url, timeout=10) as client:
        limiter = asyncio.Semaphore(concurrency)

        async def upload(number: int, pages: int, pdf: bytes):
            sample = {"number": number, "pages": pages, "poll_failures": 0}
            async with limiter:
                started = monotonic()
                try:
                    response = await client.post(
                        "/api/documents",
                        files={"file": (f"synthetic-{number}.pdf", pdf)},
                    )
                    sample["upload_seconds"] = monotonic() - started
                    sample["http_status"] = response.status_code
                    response.raise_for_status()
                    if response.status_code != 202:
                        raise ValueError("unexpected upload status")
                    sample["document_id"] = response.json()["document_id"]
                    status_url = response.headers["location"]
                    while monotonic() - started < 120:
                        try:
                            status = await client.get(status_url)
                            status.raise_for_status()
                        except httpx.HTTPError:
                            sample["poll_failures"] += 1
                        else:
                            outcome = status.json()["status"]
                            if outcome in {"completed", "failed"}:
                                sample["outcome"] = outcome
                                sample["terminal_seconds"] = monotonic() - started
                                return sample
                        await asyncio.sleep(poll_seconds)
                    raise TimeoutError("terminal status did not arrive")
                except (httpx.HTTPError, ValueError, TimeoutError) as error:
                    return {**sample, "error": type(error).__name__}

        return await asyncio.gather(*(upload(*doc) for doc in documents))


def wait_for_start(api, worker, base_url: str, worker_log: Path):
    deadline = monotonic() + 25
    while monotonic() < deadline:
        if api.poll() is not None or worker.poll() is not None:
            raise RuntimeError(
                "A process exited during startup. Check the API and worker logs."
            )
        try:
            ready = httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200
        except httpx.HTTPError:
            ready = False
        if ready and "Listening for PDF processing jobs." in worker_log.read_text(
            encoding="utf-8", errors="replace"
        ):
            return
        sleep(0.1)
    raise TimeoutError("API or worker did not start")


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def summarize(samples):
    completed = [sample for sample in samples if sample.get("outcome") == "completed"]
    result = {
        "documents": len(samples),
        "accepted": sum(sample.get("http_status") == 202 for sample in samples),
        "completed": len(completed),
        "poll_failures": sum(sample["poll_failures"] for sample in samples),
    }
    for name in ("upload_seconds", "terminal_seconds"):
        values = sorted(sample[name] for sample in completed)
        if values:
            result[name] = {
                "median": statistics.median(values),
                "p95": values[math.ceil(len(values) * 0.95) - 1],
            }
    return result


def verify_histograms(port: int, samples: list[dict]) -> dict:
    input_metrics = (
        (
            "upload",
            'local_forge_upload_handler_duration_seconds_%s{outcome="accepted"}',
            "upload_seconds",
        ),
        (
            "extraction",
            'local_forge_extraction_duration_seconds_%s{outcome="completed"}',
            "terminal_seconds",
        ),
    )
    measurements = {}
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as client:

        def query(expression: str) -> float:
            response = client.get("/api/v1/query", params={"query": expression})
            response.raise_for_status()
            (sample,) = response.json()["data"]["result"]
            return float(sample["value"][1])

        for name, metric, observed in input_metrics:
            count = query(f"sum({metric % 'count'})")
            total = query(f"sum({metric % 'sum'})")
            assert count == len(samples)
            assert 0 < total <= sum(sample[observed] for sample in samples)
            measurements[name] = {"count": int(count), "sum_seconds": total}
    return measurements


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--prometheus-port", type=int)
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--poll-seconds", type=float, default=0.1)
    parser.add_argument("--export-tail-seconds", type=float, default=0)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    api_log = args.output.with_suffix(".api.log")
    worker_log = args.output.with_suffix(".worker.log")
    base_url = f"http://127.0.0.1:{args.port}"

    with ExitStack() as processes:
        for command, path in (
            (
                ["uvicorn", "main:app", "--port", str(args.port), "--no-access-log"],
                api_log,
            ),
            (["document_worker"], worker_log),
        ):
            log = processes.enter_context(path.open("wb"))
            process = subprocess.Popen(
                [sys.executable, "-m", *command],
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONUNBUFFERED": "1"},
            )
            processes.callback(stop, process)
            if path == api_log:
                api = process
            else:
                worker = process
        wait_for_start(api, worker, base_url, worker_log)
        samples = asyncio.run(measure(base_url, args.concurrency, args.poll_seconds))
        result = summarize(samples)
        sleep(args.export_tail_seconds)
        if args.prometheus_port is not None:
            result["histograms"] = verify_histograms(args.prometheus_port, samples)
        args.output.write_text(
            json.dumps({"summary": result, "samples": samples}, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(result))

    if result["completed"] != result["documents"] or result["poll_failures"]:
        raise SystemExit("One or more benchmark requests failed.")


if __name__ == "__main__":
    main()

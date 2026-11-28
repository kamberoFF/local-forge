import argparse
import json
import re
from math import ceil
from pathlib import Path
from statistics import median
from time import monotonic

import httpx
from sqlalchemy import create_engine, text

from document_settings import DatabaseSettings
from verification.measure_retrieval import milliseconds, track_residency, unload

STANDALONE = {"question": "What is the RZK-907 inspection interval?"}
PASSAGE = "RZK-907 inspection interval: every 73 days."
FOLLOW_UP = {
    "question": "What is its inspection interval?",
    "history": [
        {"role": "user", "content": "I am looking up the RZK-907."},
        {"role": "assistant", "content": "We are discussing the RZK-907."},
    ],
}
PARAPHRASED_FOLLOW_UP = {
    "question": "How often is it inspected?",
    "history": [
        {"role": "user", "content": "Which instrument has an inspection interval?"},
        {"role": "assistant", "content": "The RZK-907 has an inspection interval."},
    ],
}


def check_fixture(manifest):
    engine = create_engine(DatabaseSettings().database_url, hide_parameters=True)
    with engine.connect() as db:
        rows = db.execute(
            text(
                "SELECT document_id, count(*) FROM document_chunks GROUP BY document_id"
            )
        )
        actual = {str(document): chunks for document, chunks in rows}
        expected = {entry["id"]: entry["chunks"] for entry in manifest.values()}
        assert len(actual) == 52 and sum(actual.values()) == 10_000
        assert actual == expected, "Published chunks differ from the archived manifest"
    engine.dispose()


def measure(api, request, source, page_text, progress):
    first_ms = None
    has_support = False
    outcome = None
    stages = []
    started = monotonic()
    with api.stream(
        "POST",
        "/api/documents/ask",
        json=request,
        headers={"X-Answer-Progress": "1"} if progress else {},
    ) as response:
        status = response.status_code
        response.raise_for_status()
        for line in response.iter_lines():
            event = json.loads(line)
            match event["type"]:
                case "progress":
                    stages.append(event["stage"])
                case "paragraph":
                    if first_ms is None:
                        first_ms = milliseconds(started)
                    if re.search(r"\b73(?:\s+|-)days?\b", event["text"], re.I):
                        has_support |= any(
                            citation["document_id"] == source
                            and citation["page_number"] == 1
                            and PASSAGE
                            in page_text[
                                citation["start_offset"] : citation["end_offset"]
                            ]
                            for citation in event["citations"]
                        )
                case "done":
                    outcome = event["outcome"]
                case "error":
                    outcome = "stream_error"
    return {
        "first_paragraph_ms": first_ms,
        "status": status,
        "outcome": outcome,
        "expected_claim_and_source": has_support,
        "stages": stages,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--prior", default="http://127.0.0.1:18089")
    parser.add_argument("--current", default="http://127.0.0.1:18090")
    parser.add_argument("--ollama", required=True)
    parser.add_argument("--warm", type=int, default=10)
    parser.add_argument("--paraphrased-follow-up", action="store_true")
    args = parser.parse_args()
    if args.warm < 1:
        parser.error("--warm must be positive")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    check_fixture(manifest)
    source = manifest["Archive handbook.pdf"]["id"]
    follow_up = PARAPHRASED_FOLLOW_UP if args.paraphrased_follow_up else FOLLOW_UP
    cases = (
        ("prior standalone", STANDALONE),
        ("current standalone", STANDALONE),
        ("current contextual", follow_up),
    )
    samples = {label: [] for label, _ in cases}
    errors = {label: 0 for label, _ in cases}
    with (
        args.results.open("x", encoding="utf-8") as output,
        httpx.Client(base_url=args.prior, timeout=90, trust_env=False) as prior,
        httpx.Client(base_url=args.current, timeout=90, trust_env=False) as current,
        httpx.Client(base_url=args.ollama, timeout=10, trust_env=False) as provider,
    ):

        def record(entry):
            output.write(json.dumps(entry) + "\n")
            output.flush()
            print(entry, flush=True)

        extraction = current.get(f"/api/documents/{source}/extraction")
        extraction.raise_for_status()
        page_text = extraction.json()["pages"][0]["text"]
        assert PASSAGE in page_text
        legacy = prior.post("/api/documents/ask", json=follow_up)
        assert legacy.status_code == 422
        record(
            {
                "ollama": provider.get("/api/version").json(),
                "corpus_documents": 52,
                "corpus_chunks": 10_000,
                "prior_contextual_http_status": legacy.status_code,
            }
        )
        for phase, cycles in (("cold", 1), ("warm", args.warm)):
            for cycle in range(cycles):
                order = (*cases[cycle % len(cases) :], *cases[: cycle % len(cases)])
                for label, request in order:
                    client = prior if label.startswith("prior") else current
                    if phase == "cold":
                        unload(provider, ("qwen3:4b", "embeddinggemma:300m"))
                    with track_residency(provider) as residency:
                        try:
                            result = measure(
                                client, request, source, page_text, client is current
                            )
                        except (httpx.HTTPError, ValueError) as error:
                            result = {"error": str(error)}
                    if (
                        result.get("expected_claim_and_source")
                        and result.get("outcome") == "answered"
                    ):
                        if phase == "warm":
                            samples[label].append(result["first_paragraph_ms"])
                    else:
                        errors[label] += 1
                    record(
                        {
                            "phase": phase,
                            "case": label,
                            **result,
                            "residency": residency,
                        }
                    )
        for label, times in samples.items():
            ordered = sorted(times)
            record(
                {
                    "case": label,
                    "warm_answers": len(times),
                    "errors": errors[label],
                    "median_ms": median(times) if times else None,
                    "p95_ms": ordered[ceil(len(times) * 0.95) - 1] if times else None,
                    "range_ms": [ordered[0], ordered[-1]] if times else None,
                }
            )
    if any(errors.values()):
        raise SystemExit("Some requests failed the answer and source checks")


if __name__ == "__main__":
    main()

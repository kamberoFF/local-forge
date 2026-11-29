import argparse
import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Event
from time import monotonic

import httpx
import pymupdf
from sqlalchemy import create_engine, text

from document_retrieval import DocumentRetrieval
from document_settings import DatabaseSettings
from ollama_embeddings import EMBEDDING_MODEL, OllamaEmbeddings, OllamaEmbeddingSettings
from ollama_service import OllamaSettings
from verification.retrieval_fixture import FIXTURES, QUESTIONS, pdf_bytes

KNOWN = ("exact", "paraphrase", "multilingual")


def milliseconds(since: float) -> float:
    return round((monotonic() - since) * 1000, 3)


def residents(provider: httpx.Client) -> list[dict]:
    response = provider.get("/api/ps")
    response.raise_for_status()
    models = response.json()["models"]
    keys = ("name", "digest", "size", "size_vram", "context_length")
    return [
        {key: model.get(key) for key in keys}
        for model in sorted(models, key=lambda item: item["name"])
    ]


@contextmanager
def track_residency(provider: httpx.Client) -> Iterator[list]:
    started = monotonic()
    states = [{"elapsed_ms": 0, "models": residents(provider)}]
    done = Event()

    def sample() -> None:
        while not done.wait(0.1):
            current = residents(provider)
            if current != states[-1]["models"]:
                states.append({"elapsed_ms": milliseconds(started), "models": current})

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(sample)
        try:
            yield states
        finally:
            done.set()
            future.result()
            states.append(
                {"elapsed_ms": milliseconds(started), "models": residents(provider)}
            )


def unload(provider: httpx.Client, names: tuple[str, ...]) -> None:
    for model in names:
        provider.post(
            "/api/generate", json={"model": model, "keep_alive": 0}
        ).raise_for_status()
    done = Event()
    until = monotonic() + 8
    while monotonic() < until:
        if not residents(provider):
            return
        done.wait(0.1)
    raise AssertionError("Cold trial still has resident models")


def fetch_answer(
    api: httpx.Client, question: str, *, document_ids: list[str] | None = None
) -> tuple[list[dict], dict]:
    request: dict[str, str | list[str]] = {"question": question}
    if document_ids is not None:
        request["document_ids"] = document_ids
    events = []
    first = None
    start = monotonic()
    with api.stream("POST", "/api/documents/ask", json=request) as response:
        response.raise_for_status()
        assert response.headers["content-type"].startswith("application/x-ndjson")
        assert response.headers["cache-control"] == "no-store"
        for line in response.iter_lines():
            event = json.loads(line)
            events.append(event)
            if first is None and event["type"] == "paragraph":
                first = milliseconds(start)
    return events, {"first_paragraph_ms": first, "answer_ms": milliseconds(start)}


def verify_answer(api, engine, files, key, events):
    assert events, "Answer stream was empty"
    expected = QUESTIONS[key][1:]
    if expected[0] is None:
        assert events == [{"type": "done", "outcome": "insufficient_evidence"}], events
        return None
    assert events[-1] == {"type": "done", "outcome": "answered"}, events
    joined = " ".join(record["text"] for record in events[:-1]).casefold()
    if key == "multilingual":
        assert "четири" in joined or "4" in joined or "four" in joined, joined
    elif expected[2]:
        assert expected[2].casefold() in joined, joined

    filename, page_number, _ = expected
    expected_source = (files[filename]["id"], page_number)
    recorded = []
    for record in events[:-1]:
        assert record["type"] == "paragraph" and record["citations"]
        with engine.connect() as connection:
            for citation in record["citations"]:
                row = connection.execute(
                    text(
                        "SELECT c.page_number,c.start_offset,c.end_offset,c.chunk_text,"
                        " c.document_id,d.filename"
                        " FROM document_chunks c JOIN documents d USING (document_id)"
                        " WHERE chunk_id = :id"
                    ),
                    {"id": citation["chunk_id"]},
                ).one()
                assert (str(row.document_id), row.filename) == (
                    citation["document_id"],
                    citation["filename"],
                )
                assert (row.page_number, row.start_offset, row.end_offset) == (
                    citation["page_number"],
                    citation["start_offset"],
                    citation["end_offset"],
                )
                if (str(row.document_id), row.page_number) == expected_source:
                    recorded.append(row)
    assert recorded, (key, expected_source, events)
    document_id, page_number = expected_source
    extraction = api.get(f"/api/documents/{document_id}/extraction")
    extraction.raise_for_status()
    saved_text = extraction.json()["pages"][page_number - 1]["text"]
    for row in recorded:
        assert saved_text[row.start_offset : row.end_offset] == row.chunk_text
    return expected_source


def expected_raster(files, filename, page):
    original = pdf_bytes(FIXTURES[filename])
    assert sha256(original).hexdigest() == files[filename]["sha256"]
    with pymupdf.open(stream=original) as pdf:
        source = pdf[page - 1]
        scale = min(2, 1600 / max(source.rect.width, source.rect.height))
        return source.get_pixmap(matrix=pymupdf.Matrix(scale, scale))


def preview(api, files, filename, source):
    document_id, page_number = source
    start = monotonic()
    response = api.get(f"/api/documents/{document_id}/pages/{page_number}/preview")
    elapsed = milliseconds(start)
    response.raise_for_status()
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    actual = pymupdf.Pixmap(response.content)
    expected = expected_raster(files, filename, page_number)
    assert (actual.width, actual.height, actual.samples) == (
        expected.width,
        expected.height,
        expected.samples,
    )
    return elapsed


def highlighted_source(api, files, filename, source, events, pool):
    citation = next(
        citation
        for event in events[:-1]
        for citation in event["citations"]
        if (citation["document_id"], citation["page_number"]) == source
    )
    start = citation.get("highlight_start_offset", citation["start_offset"])
    end = citation.get("highlight_end_offset", citation["end_offset"])
    document_id, page_number = source
    path = f"/api/documents/{document_id}/pages/{page_number}"

    def read(suffix, **kwargs):
        started = monotonic()
        response = api.get(f"{path}/{suffix}", **kwargs)
        elapsed = milliseconds(started)
        response.raise_for_status()
        assert response.headers["cache-control"] == "no-store"
        return response, elapsed

    started = monotonic()
    text_future = pool.submit(read, "text")
    png_future = pool.submit(read, "preview", params={"start": start, "end": end})
    text_response, text_ms = text_future.result()
    png_response, png_ms = png_future.result()
    source_ms = milliseconds(started)

    page_text = text_response.json()
    with pymupdf.open(stream=pdf_bytes(FIXTURES[filename])) as pdf:
        authored = pdf[page_number - 1].get_text("text", sort=True)
    assert page_text == {"page_number": page_number, "text": authored}
    assert 0 <= start < end <= len(authored)
    assert png_response.headers["content-type"] == "image/png"
    assert png_response.headers["x-pdf-highlight"] == "applied"
    actual = pymupdf.Pixmap(png_response.content)
    expected = expected_raster(files, filename, page_number)
    assert (actual.width, actual.height) == (expected.width, expected.height)
    assert actual.samples != expected.samples
    return {
        "source_text_ms": text_ms,
        "highlighted_preview_ms": png_ms,
        "highlighted_source_ms": source_ms,
        "highlight_range": [start, end],
        "full_chunk_fallback": "highlight_start_offset" not in citation,
    }


async def measure_search(
    path: Path, settings: OllamaEmbeddingSettings, warm_trials: int
) -> AsyncIterator[dict]:
    retrieval = DocumentRetrieval(DatabaseSettings(), settings)
    async with OllamaEmbeddings(settings) as embeddings:
        for key, (question, *_) in QUESTIONS.items():
            vector = await embeddings.embed_question(question)
            plans = retrieval.explain_candidates(
                question, vector, settings.expected_digest
            )
            for branch, plan in plans.items():
                path.with_name(f"{key}-{branch}-plan.txt").write_text(
                    "\n".join(plan) + "\n", encoding="utf-8"
                )
        for trial in range(warm_trials):
            key = KNOWN[trial % len(KNOWN)]
            question = QUESTIONS[key][0]
            start = monotonic()
            vector = await embeddings.embed_question(question)
            embedding_ms = milliseconds(start)
            start = monotonic()
            result = retrieval.search_embedded(
                question, vector, settings.expected_digest
            )
            retrieval_ms = milliseconds(start)
            yield {
                "trial": "search",
                "question": key,
                "embedding_ms": embedding_ms,
                "retrieval_ms": retrieval_ms,
                "returned": len(result),
            }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--api", default="http://127.0.0.1:18084")
    parser.add_argument("--warm", type=int, default=30)
    parser.add_argument("--cold", type=int, default=3)
    parser.add_argument("--highlighted", action="store_true")
    args = parser.parse_args()
    args.results.parent.mkdir(parents=True, exist_ok=True)
    if args.results.exists():
        parser.error("Choose a new results file for each run")

    embedding = OllamaEmbeddingSettings()
    ollama = OllamaSettings()
    assert str(embedding.base_url) == str(ollama.base_url), (
        "Use one dedicated Ollama origin"
    )
    names = (EMBEDDING_MODEL, ollama.model)
    files = json.loads(args.manifest.read_text(encoding="utf-8"))
    engine = create_engine(DatabaseSettings().database_url, hide_parameters=True)
    failures = 0

    def write(record):
        with args.results.open("a", encoding="utf-8") as output:
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(
            record["trial"],
            record.get("question", ""),
            record.get("error", "ok"),
            flush=True,
        )

    with (
        httpx.Client(base_url=args.api, timeout=180) as api,
        httpx.Client(
            base_url=str(ollama.base_url), timeout=10, trust_env=False
        ) as provider,
        ThreadPoolExecutor(max_workers=2) as source_pool,
    ):
        write(
            {
                "trial": "environment",
                "documents": len(files),
                "chunks": sum(value["chunks"] for value in files.values()),
                "ollama": provider.get("/api/version").json(),
                "models": [
                    {key: info[key] for key in ("name", "digest", "size")}
                    for info in provider.get("/api/tags").json()["models"]
                    if info["name"] in names
                ],
            }
        )
        preview(
            api, files, "Archive handbook.pdf", (files["Archive handbook.pdf"]["id"], 2)
        )
        batches = [("functional", question) for question in QUESTIONS]
        groups = max(1, args.cold)
        for group in range(groups):
            if group < args.cold:
                batches.append(("cold", KNOWN[group % len(KNOWN)]))
            from_trial = group * args.warm // groups
            to_trial = (group + 1) * args.warm // groups
            batches.extend(
                ("warm", KNOWN[index % len(KNOWN)])
                for index in range(from_trial, to_trial)
            )
        for trial, (kind, key) in enumerate(batches):
            result = {"trial": kind, "question": key}
            try:
                if kind == "cold":
                    unload(provider, names)
                question, filename, *_ = QUESTIONS[key]
                with track_residency(provider) as states:
                    events, timing = fetch_answer(api, question)
                result["residency"] = states
                result.update(timing)
                source = verify_answer(api, engine, files, key, events)
                if source is not None:
                    result["source"] = source
                    highlight_first = (
                        args.highlighted and kind == "warm" and trial % 2 == 1
                    )
                    if highlight_first:
                        result.update(
                            highlighted_source(
                                api, files, filename, source, events, source_pool
                            )
                        )
                    result["preview_ms"] = preview(api, files, filename, source)
                    if args.highlighted and not highlight_first:
                        result.update(
                            highlighted_source(
                                api, files, filename, source, events, source_pool
                            )
                        )
                else:
                    result["outcome"] = "insufficient_evidence"
            except Exception as error:
                failures += 1
                result["error"] = f"{type(error).__name__}: {error}"
            write(result)

    async def run_search():
        async for record in measure_search(args.results, embedding, args.warm):
            write(record)

    asyncio.run(run_search())
    engine.dispose()
    if failures:
        raise SystemExit(f"{failures} answer trials failed")


if __name__ == "__main__":
    main()

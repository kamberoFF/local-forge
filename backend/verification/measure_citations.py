import argparse
import asyncio
import json
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

import httpx
from sqlalchemy import create_engine

from document_retrieval import DocumentRetrieval, RetrievedChunk
from document_settings import DatabaseSettings
from ollama_embeddings import EMBEDDING_MODEL, OllamaEmbeddingSettings
from ollama_service import OllamaSettings
from verification.citation_fixture import FILENAME, PAGES, UNKNOWN, citation_pdf
from verification.measure_retrieval import fetch_answer, residents


class ExpectedRange(TypedDict):
    document_id: str
    page_number: int
    start: int
    end: int


def _contains(
    expected: ExpectedRange | None, source: dict, start: int, end: int
) -> bool:
    return (
        expected is not None
        and source["document_id"] == expected["document_id"]
        and source["page_number"] == expected["page_number"]
        and start <= expected["start"] < expected["end"] <= end
    )


def score_citations(expected: ExpectedRange | None, citations: list[dict]) -> dict:
    counts = dict.fromkeys(
        (
            "streamed_citation_hits",
            "highlight_coverage_hits",
            "exact_highlight_hits",
            "full_chunk_fallbacks",
            "wrong_line_highlights",
        ),
        0,
    )
    scored = set()
    for source in citations:
        chunk_range = (source["start_offset"], source["end_offset"])
        start, end = (
            source.get("highlight_start_offset"),
            source.get("highlight_end_offset"),
        )
        if start is None and end is None:
            start, end = chunk_range
        assert type(start) is int and type(end) is int, source
        assert 0 <= chunk_range[0] <= start < end <= chunk_range[1], source
        identity = (source["chunk_id"], start, end)
        if identity in scored:
            continue
        scored.add(identity)
        counts["full_chunk_fallbacks"] += (start, end) == chunk_range
        counts["streamed_citation_hits"] += _contains(expected, source, *chunk_range)
        covered = _contains(expected, source, start, end)
        counts["highlight_coverage_hits"] += covered
        if expected is not None and covered:
            counts["exact_highlight_hits"] += (start, end) == (
                expected["start"],
                expected["end"],
            )
        if (
            expected is not None
            and source["document_id"] == expected["document_id"]
            and source["page_number"] == expected["page_number"]
            and not covered
        ):
            counts["wrong_line_highlights"] += 1
    return counts


def _chunk_coordinates(chunk: RetrievedChunk) -> dict:
    return {
        "chunk_id": str(chunk.chunk_id),
        "document_id": str(chunk.document_id),
        "page_number": chunk.page_number,
        "start_offset": chunk.start_offset,
        "end_offset": chunk.end_offset,
    }


def _measure_case(
    api: httpx.Client,
    retrieval: DocumentRetrieval,
    question: str,
    expected: ExpectedRange | None,
) -> dict:
    ranked = [
        _chunk_coordinates(chunk) for chunk in asyncio.run(retrieval.search(question))
    ]
    final_hit_ranks = [
        rank
        for rank, source in enumerate(ranked, 1)
        if _contains(expected, source, source["start_offset"], source["end_offset"])
    ]
    events, timing = fetch_answer(api, question)
    assert events and events[-1]["type"] == "done", events
    assert all(event["type"] == "paragraph" for event in events[:-1]), events
    citations = [
        citation for paragraph in events[:-1] for citation in paragraph["citations"]
    ]
    return {
        "expected": expected,
        "final_hit_ranks": final_hit_ranks,
        "final_retrieval": ranked,
        "streamed_citations": citations,
        **score_citations(expected, citations),
        "outcome": events[-1]["outcome"],
        "paragraphs": len(events) - 1,
        **timing,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--api", default="http://127.0.0.1:18084")
    args = parser.parse_args()
    if args.results.exists():
        parser.error("Choose a new results file for each run")
    files = json.loads(args.manifest.read_text(encoding="utf-8"))
    fixture = files[FILENAME]
    assert fixture["sha256"] == sha256(citation_pdf()).hexdigest(), FILENAME

    database = DatabaseSettings()
    engine = create_engine(database.database_url, hide_parameters=True)
    try:
        with engine.connect() as connection:
            chunks_by_revision = dict(
                connection.exec_driver_sql(
                    "SELECT chunking_revision, count(*) FROM document_chunks"
                    " JOIN document_index_jobs USING (document_id)"
                    " GROUP BY chunking_revision ORDER BY chunking_revision"
                ).all()
            )
    finally:
        engine.dispose()
    assert sum(chunks_by_revision.values()) == sum(
        file["chunks"] for file in files.values()
    ), (chunks_by_revision, "Published chunk count differs from the manifest")
    embedding = OllamaEmbeddingSettings()
    ollama = OllamaSettings()
    assert str(embedding.base_url) == str(ollama.base_url), (
        "Use one dedicated Ollama origin"
    )
    retrieval = DocumentRetrieval(database, embedding)
    args.results.parent.mkdir(parents=True, exist_ok=True)
    with (
        httpx.Client(base_url=args.api, timeout=180) as api,
        httpx.Client(
            base_url=str(ollama.base_url), timeout=10, trust_env=False
        ) as provider,
        args.results.open("x", encoding="utf-8") as output,
    ):
        version = provider.get("/api/version")
        version.raise_for_status()
        models = provider.get("/api/tags")
        models.raise_for_status()
        environment = {
            "type": "environment",
            "documents": len(files),
            "chunks_by_revision": chunks_by_revision,
            "fixture": fixture,
            "ollama": version.json()["version"],
            "models": [
                {key: model[key] for key in ("name", "digest", "size")}
                for model in models.json()["models"]
                if model["name"] in (EMBEDDING_MODEL, ollama.model)
            ],
            "residents": residents(provider),
        }
        output.write(json.dumps(environment) + "\n")
        for page_number, page in enumerate(PAGES, 1):
            response = api.get(
                f"/api/documents/{fixture['id']}/pages/{page_number}/text"
            )
            response.raise_for_status()
            saved = response.json()
            assert saved["page_number"] == page_number
            assert saved["text"] == "\n".join(page.lines), (
                page.key,
                "Saved text differs from the authored fixture",
            )
            start, end = page.range
            expected: ExpectedRange = {
                "document_id": fixture["id"],
                "page_number": page_number,
                "start": start,
                "end": end,
            }
            result = _measure_case(api, retrieval, page.question, expected)
            output.write(json.dumps({"question": page.key, **result}) + "\n")
            output.flush()
            print(
                page.key,
                f"retrieval ranks={result['final_hit_ranks']}",
                f"citation hits={result['streamed_citation_hits']}",
                f"coverage={result['highlight_coverage_hits']}",
                f"exact={result['exact_highlight_hits']}",
                f"fallbacks={result['full_chunk_fallbacks']}",
                f"wrong lines={result['wrong_line_highlights']}",
                f"outcome={result['outcome']}",
                flush=True,
            )

        result = _measure_case(api, retrieval, UNKNOWN, None)
        output.write(json.dumps({"question": "unknown", **result}) + "\n")
        print("unknown", result["outcome"], flush=True)
        assert (
            result["outcome"] == "insufficient_evidence"
            and not result["streamed_citations"]
            and result["paragraphs"] == 0
        ), result


if __name__ == "__main__":
    main()

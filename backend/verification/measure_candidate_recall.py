import argparse
import asyncio
import json
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import create_engine, text

from document_retrieval import (
    _CANDIDATE_LIMIT,
    _RESULT_LIMIT,
    _RRF_K,
    CandidateRanks,
    DocumentRetrieval,
)
from document_settings import DatabaseSettings
from ollama_embeddings import EMBEDDING_MODEL, OllamaEmbeddings, OllamaEmbeddingSettings
from verification.retrieval_fixture import FIXTURES, QUESTIONS, expected_uploads

_TERRAPIN = "Terrapin field guide.pdf"
_ARCHIVE = "Archive handbook.pdf"
_CASES = {
    key: (question, filename, page)
    for key, (question, filename, page, _) in QUESTIONS.items()
} | {
    "terrapin-documented-miss": (
        "How should staff keep newborn turtles warm right after they arrive?",
        _TERRAPIN,
        1,
    ),
    "terrapin-enclosure-en": (
        "How can their enclosure protect newborn turtles from getting cold?",
        _TERRAPIN,
        1,
    ),
    "terrapin-covering-en": (
        "What should caretakers drape over the newly hatched reptiles' pen to prevent chilling?",
        _TERRAPIN,
        1,
    ),
    "inspection-identifier-en": (
        "How often does RZK-907 have to be checked?",
        _ARCHIVE,
        1,
    ),
    "anchor-pedestal-en": (
        "What alloy is used for the pedestal beneath the ornament shaped like a winged anchor?",
        _TERRAPIN,
        2,
    ),
    "inspection-identifier-bg": (
        "През какъв период трябва да се проверява RZK-907?",
        _ARCHIVE,
        1,
    ),
    "cabinet-parts-bg": ("На колко части е разделен шкафът за документи?", _ARCHIVE, 3),
    "cabinet-compartments-bg": (
        "Какъв е броят на отделенията на шкафа в архива?",
        _ARCHIVE,
        3,
    ),
    "terrapin-covering-bg": (
        "С какво да завият току-що излюпените костенурки, за да задържат топлината си?",
        _TERRAPIN,
        1,
    ),
}


def _load_corpus(settings: DatabaseSettings, manifest_path: Path) -> tuple[dict, dict]:
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    counts = {name: sum(map(bool, pages)) for name, pages in expected_uploads(True)}
    assert {name: row["chunks"] for name, row in manifest.items()} == counts, (
        "Use the standalone 10,000-chunk retrieval fixture manifest"
    )
    expected = {
        (UUID(manifest[name]["id"]), name): count for name, count in counts.items()
    }
    engine = create_engine(
        settings.database_url, isolation_level="REPEATABLE READ", hide_parameters=True
    )
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
            published = connection.execute(
                text("""
                    SELECT document_id, filename, chunking_revision, count(*)
                    FROM document_chunks
                    JOIN document_index_jobs USING (document_id)
                    JOIN documents USING (document_id)
                    WHERE documents.upload_check_at IS NULL
                      AND documents.status = 'completed'
                      AND document_index_jobs.status = 'indexed'
                    GROUP BY document_id, filename, chunking_revision
                """)
            ).all()
            assert {(uid, name): count for uid, name, _, count in published} == expected
            assert connection.scalar(
                text("SELECT count(*) FROM document_chunks")
            ) == sum(counts.values())
            revisions: dict[int, int] = {}
            for _, _, revision, count in published:
                revisions[revision] = revisions.get(revision, 0) + count
            source_rows = connection.execute(
                text("""
                    SELECT chunk_id, document_id, filename, page_number,
                           start_offset, end_offset, chunk_text
                    FROM document_chunks
                    JOIN documents USING (document_id)
                    WHERE document_id IN (:archive, :terrapin)
                """),
                {
                    "archive": UUID(manifest[_ARCHIVE]["id"]),
                    "terrapin": UUID(manifest[_TERRAPIN]["id"]),
                },
            ).mappings()
            sources = {}
            for source in source_rows:
                name, page = source["filename"], source["page_number"]
                authored_page = FIXTURES[name][page - 1]
                assert source["chunk_text"].split() == authored_page.split(), (
                    name,
                    page,
                )
                assert (name, page) not in sources
                sources[name, page] = {
                    key: str(value) if isinstance(value, UUID) else value
                    for key, value in source.items()
                    if key != "chunk_text"
                }
            postgres = connection.scalar(text("SHOW server_version"))
            pgvector = connection.scalar(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
    finally:
        engine.dispose()

    return {
        "files": len(published),
        "chunks_by_revision": revisions,
        "manifest_sha256": sha256(manifest_bytes).hexdigest(),
        "postgres": postgres,
        "pgvector": pgvector,
    }, sources


def _rank(chunk_id: UUID | None, order: tuple[UUID, ...]) -> int | None:
    return next((rank for rank, item in enumerate(order, 1) if item == chunk_id), None)


def _score(expected: UUID | None, ranks: CandidateRanks, top: tuple[UUID, ...]) -> dict:
    branch_ranks = {
        "lexical": _rank(expected, ranks.lexical),
        "vector": _rank(expected, ranks.vector),
        "fused": _rank(expected, ranks.fused),
        "top_five": _rank(expected, top),
    }
    if expected is None:
        outcome = "no_expected_source"
    elif branch_ranks["top_five"] is not None:
        outcome = "top_five_hit"
    elif branch_ranks["fused"] is not None:
        outcome = "below_cutoff"
    else:
        outcome = "candidate_miss"
    return {"expected_ranks": branch_ranks, "outcome": outcome}


async def _measure(manifest: Path) -> list[dict]:
    database = DatabaseSettings()
    corpus, sources = _load_corpus(database, manifest)
    model = OllamaEmbeddingSettings()
    retrieval = DocumentRetrieval(database, model)
    async with httpx.AsyncClient(
        base_url=str(model.base_url), timeout=model.request_timeout, trust_env=False
    ) as api:
        version = (await api.get("/api/version")).raise_for_status().json()["version"]
    rows = [
        {
            "schema_version": 1,
            "corpus": corpus,
            "ollama_version": version,
            "embedding_model": EMBEDDING_MODEL,
            "embedding_digest": model.expected_digest,
            "candidate_limit_per_branch": _CANDIDATE_LIMIT,
            "rrf_k": _RRF_K,
            "result_limit": _RESULT_LIMIT,
        }
    ]
    async with OllamaEmbeddings(model) as embeddings:
        for key, (question, name, page) in _CASES.items():
            expected = None if name is None else sources[name, page]
            expected_id = None if expected is None else UUID(expected["chunk_id"])
            embedding = await embeddings.embed_question(question)
            ranks, chunks = retrieval.search_embedded_with_candidates(
                question, embedding, model.expected_digest
            )
            top = tuple(chunk.chunk_id for chunk in chunks)
            assert top == ranks.fused[:_RESULT_LIMIT]
            assert set(ranks.fused) == set(ranks.vector) | set(ranks.lexical)
            result = _score(expected_id, ranks, top)
            rows.append(
                {
                    "case": key,
                    "question": question,
                    "expected_source": expected,
                    "lexical_candidates": [str(chunk_id) for chunk_id in ranks.lexical],
                    "vector_candidates": [str(chunk_id) for chunk_id in ranks.vector],
                    "fused_candidates": [str(chunk_id) for chunk_id in ranks.fused],
                    "top_five": [str(chunk_id) for chunk_id in top],
                    **result,
                }
            )
            print(key, result["outcome"], result["expected_ranks"], flush=True)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rows = asyncio.run(_measure(args.manifest))
    with args.output.open("x", encoding="utf-8") as output:
        for row in rows:
            output.write(json.dumps(row, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()

import argparse
import asyncio
import json
import re
from pathlib import Path
from statistics import median
from uuid import UUID

import httpx
from sqlalchemy import create_engine

from document_retrieval import _RESULT_LIMIT, DocumentRetrieval
from document_settings import DatabaseSettings
from ollama_embeddings import EMBEDDING_MODEL, OllamaEmbeddings, OllamaEmbeddingSettings
from ollama_service import OllamaSettings
from verification.measure_candidate_recall import _CASES, _load_corpus, _score
from verification.measure_retrieval import (
    KNOWN,
    fetch_answer,
    track_residency,
    verify_answer,
)
from verification.retrieval_fixture import QUESTIONS

SCOPES = ("whole_library", "selected_pdf")
PLAN_CASES = {"exact", "terrapin-documented-miss", "multilingual"}


def document_ids(files, name):
    return (UUID(files[name or "Archive handbook.pdf"]["id"]),)


async def replay(database, model, files, sources, record, plans_path):
    retrieval = DocumentRetrieval(database, model)
    with plans_path.open("x", encoding="utf-8") as plan_file:
        async with OllamaEmbeddings(model) as embeddings:
            for index, (case, (question, filename, page)) in enumerate(_CASES.items()):
                expected = sources[filename, page] if filename else None
                expected_id = UUID(expected["chunk_id"]) if expected else None
                selection = document_ids(files, filename)
                vector = await embeddings.embed_question(question)
                order = SCOPES[::-1] if index % 2 else SCOPES
                for scope in order:
                    scoped = selection if scope == "selected_pdf" else None
                    ranks, chunks = retrieval.search_embedded_with_candidates(
                        question, vector, model.expected_digest, document_ids=scoped
                    )
                    top = tuple(chunk.chunk_id for chunk in chunks)
                    assert top == ranks.fused[:_RESULT_LIMIT]
                    assert set(ranks.fused) == set(ranks.lexical) | set(ranks.vector)
                    assert scoped is None or all(
                        chunk.document_id in scoped for chunk in chunks
                    )
                    record(
                        {
                            "kind": "candidates",
                            "case": case,
                            "question": question,
                            "scope": scope,
                            "document_ids": [str(uid) for uid in scoped]
                            if scoped
                            else None,
                            "expected_source": expected,
                            "lexical_candidates": list(map(str, ranks.lexical)),
                            "vector_candidates": list(map(str, ranks.vector)),
                            "fused_candidates": list(map(str, ranks.fused)),
                            "top_five": list(map(str, top)),
                            **_score(expected_id, ranks, top),
                        }
                    )
                    if case in PLAN_CASES:
                        plans = retrieval.explain_candidates(
                            question, vector, model.expected_digest, document_ids=scoped
                        )
                        for branch, lines in plans.items():
                            if plan_file.tell():
                                plan_file.write("\n")
                            plan_file.write(f"{case} / {scope} / {branch}\n")
                            plan = "\n".join(lines)
                            plan_file.write(
                                re.sub(
                                    r"'\[(?:[-+\d.eE]+,)*[-+\d.eE]+\]'::vector",
                                    "'[768 values]'::vector",
                                    plan,
                                )
                            )
                            plan_file.write("\n")


def sample(api, provider, engine, files, key, scope, model_names):
    question, filename, *_ = QUESTIONS[key]
    selected = [files[filename]["id"]] if scope == "selected_pdf" else None
    result = {"document_ids": selected}
    with track_residency(provider) as residency:
        try:
            events, timing = fetch_answer(api, question, document_ids=selected)
            result.update(
                timing,
                events=events,
                outcome=events[-1].get("outcome", events[-1].get("code"))
                if events
                else None,
            )
            verify_answer(api, engine, files, key, events)
            assert selected is None or all(
                citation["document_id"] in selected
                for event in events
                for citation in event.get("citations", [])
            )
            result["expected_answer_and_source"] = True
        except httpx.HTTPStatusError as error:
            result["http_status"] = error.response.status_code
            result["error"] = f"{type(error).__name__}: {error}"
        except (AssertionError, ValueError, httpx.HTTPError) as error:
            result["error"] = f"{type(error).__name__}: {error}"
    result["residency"] = residency
    result["both_models_fully_resident"] = all(
        {model["name"] for model in state["models"]} == model_names
        and all(model["size"] == model["size_vram"] for model in state["models"])
        for state in residency
    )
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("samples", type=Path)
    parser.add_argument("plans", type=Path)
    parser.add_argument("--api", default="http://127.0.0.1:18092")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    database = DatabaseSettings()
    embedding = OllamaEmbeddingSettings()
    chat = OllamaSettings()
    assert embedding.base_url == chat.base_url, "Use one dedicated Ollama origin"
    model_names = {EMBEDDING_MODEL, chat.model}
    corpus, sources = _load_corpus(database, args.manifest)
    files = json.loads(args.manifest.read_text(encoding="utf-8"))
    engine = create_engine(database.database_url, hide_parameters=True)
    failures = 0
    try:
        with (
            args.samples.open("x", encoding="utf-8") as output,
            httpx.Client(base_url=args.api, timeout=90, trust_env=False) as api,
            httpx.Client(
                base_url=str(chat.base_url), timeout=10, trust_env=False
            ) as provider,
        ):

            def record(row):
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
                output.flush()
                print(
                    row["kind"],
                    row.get("case", ""),
                    row.get("scope", ""),
                    row.get("error", row.get("outcome", "")),
                    flush=True,
                )

            version = provider.get("/api/version").raise_for_status().json()["version"]
            models = provider.get("/api/tags").raise_for_status().json()["models"]
            installed = {
                row["name"]: row["digest"]
                for row in models
                if row["name"] in model_names
            }
            assert installed[EMBEDDING_MODEL] == embedding.expected_digest
            assert chat.model in installed
            record(
                {
                    "kind": "environment",
                    "corpus": corpus,
                    "ollama": version,
                    "model_digests": installed,
                }
            )
            asyncio.run(replay(database, embedding, files, sources, record, args.plans))
            warmup = sample(
                api, provider, engine, files, "exact", "whole_library", model_names
            )
            record(
                {"kind": "warmup", "case": "exact", "scope": "whole_library", **warmup}
            )
            assert warmup.get("expected_answer_and_source"), warmup
            times = {scope: [] for scope in SCOPES}
            scope_failures = dict.fromkeys(SCOPES, 0)
            pair = 0
            for _ in range(args.repeats):
                for key in KNOWN:
                    order = SCOPES[::-1] if pair % 2 else SCOPES
                    pair += 1
                    for scope in order:
                        result = sample(
                            api, provider, engine, files, key, scope, model_names
                        )
                        record(
                            {
                                "kind": "warm",
                                "pair": pair,
                                "case": key,
                                "scope": scope,
                                **result,
                            }
                        )
                        if (
                            result.get("expected_answer_and_source")
                            and result["both_models_fully_resident"]
                        ):
                            times[scope].append(result["first_paragraph_ms"])
                        else:
                            scope_failures[scope] += 1
            for scope, values in times.items():
                record(
                    {
                        "kind": "summary",
                        "scope": scope,
                        "samples": len(values),
                        "failures": scope_failures[scope],
                        "median_ms": median(values) if values else None,
                        "range_ms": [min(values), max(values)] if values else None,
                    }
                )
            failures = sum(scope_failures.values())
    finally:
        engine.dispose()
    if failures:
        raise SystemExit(
            f"{failures} warm requests failed the answer, source, or residency checks"
        )


if __name__ == "__main__":
    main()

import asyncio
from collections import defaultdict
from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import ValidationError
from sqlalchemy import Text, bindparam, create_engine, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from document_index_schema import IndexContract, StoredChunk, Vector
from document_schema import StoredDocument
from document_settings import DatabaseSettings
from ollama_embeddings import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
    EmbeddingError,
    OllamaEmbeddings,
    OllamaEmbeddingSettings,
)

_CANDIDATE_LIMIT = 20
_RESULT_LIMIT = 5
_RRF_K = 60
_PUBLISHED_CHUNKS = """
    FROM document_chunks AS chunk
    JOIN document_index_jobs AS job USING (document_id)
    JOIN documents AS document USING (document_id)
    WHERE document.upload_check_at IS NULL
      AND document.status = 'completed'
      AND job.status = 'indexed'
"""
_HAS_PUBLISHED_CHUNKS = text(f"SELECT EXISTS (SELECT 1 {_PUBLISHED_CHUNKS})")
# Keep the inner ordering to just the cosine operator so PostgreSQL can use HNSW.
_VECTOR_SQL = f"""
    SELECT chunk_id FROM (
        SELECT chunk.chunk_id, chunk.embedding <=> :embedding AS distance
        {_PUBLISHED_CHUNKS}
        ORDER BY distance
        LIMIT {_CANDIDATE_LIMIT}
    ) AS nearest
    ORDER BY distance, chunk_id
"""
# The query text stays bound. PostgreSQL quotes each parsed tsquery before ORing it.
_LEXICAL_SQL = f"""
    WITH search AS MATERIALIZED (
        SELECT CAST(string_agg(
            NULLIF(CAST(plainto_tsquery('simple', term) AS text), ''), ' | '
        ) AS tsquery) AS terms
        FROM unnest(tsvector_to_array(to_tsvector('simple', :question))) AS lexemes(term)
    )
    SELECT chunk.chunk_id
    {_PUBLISHED_CHUNKS}
      AND (SELECT terms FROM search) IS NOT NULL
      AND to_tsvector('simple', chunk.chunk_text) @@ (SELECT terms FROM search)
    ORDER BY ts_rank(to_tsvector('simple', chunk.chunk_text), (SELECT terms FROM search)) DESC,
             chunk.chunk_id
    LIMIT {_CANDIDATE_LIMIT}
"""
_EMBEDDING_PARAMETER = bindparam("embedding", type_=Vector(EMBEDDING_DIMENSIONS))
_QUESTION_PARAMETER = bindparam("question", type_=Text())
_VECTOR_CANDIDATES = text(_VECTOR_SQL).bindparams(_EMBEDDING_PARAMETER)
_LEXICAL_CANDIDATES = text(_LEXICAL_SQL).bindparams(_QUESTION_PARAMETER)
_EXPLAIN_VECTOR = text("EXPLAIN (ANALYZE, BUFFERS) " + _VECTOR_SQL).bindparams(
    _EMBEDDING_PARAMETER
)
_EXPLAIN_LEXICAL = text("EXPLAIN (ANALYZE, BUFFERS) " + _LEXICAL_SQL).bindparams(
    _QUESTION_PARAMETER
)


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    chunk_id: UUID
    document_id: UUID
    filename: str | None
    page_number: int
    start_offset: int
    end_offset: int
    text: str


@dataclass(frozen=True, slots=True)
class CandidateRanks:
    vector: tuple[UUID, ...]
    lexical: tuple[UUID, ...]
    fused: tuple[UUID, ...]


class RetrievalError(Exception):
    def __init__(self) -> None:
        super().__init__("Document retrieval is unavailable.")


def _prepare_search(session: Session, embedding_digest: str) -> None:
    contract = session.execute(
        select(IndexContract.embedding_model, IndexContract.embedding_digest)
    ).one_or_none()
    if contract != (EMBEDDING_MODEL, embedding_digest):
        raise RetrievalError()
    session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))


def _load_chunks(
    session: Session, ordered_ids: list[UUID]
) -> tuple[RetrievedChunk, ...]:
    if not ordered_ids:
        return ()
    rows = session.execute(
        select(
            StoredChunk.chunk_id,
            StoredChunk.document_id,
            StoredDocument.filename,
            StoredChunk.page_number,
            StoredChunk.start_offset,
            StoredChunk.end_offset,
            StoredChunk.chunk_text,
        )
        .join(StoredDocument, StoredDocument.document_id == StoredChunk.document_id)
        .where(StoredChunk.chunk_id.in_(ordered_ids))
    )
    chunks = (RetrievedChunk(*row) for row in rows)
    by_id = {chunk.chunk_id: chunk for chunk in chunks}
    return tuple(by_id[chunk_id] for chunk_id in ordered_ids)


class DocumentRetrieval:
    def __init__(
        self,
        settings: DatabaseSettings,
        embedding_settings: OllamaEmbeddingSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        engine = create_engine(
            settings.database_url,
            hide_parameters=True,
            pool_pre_ping=True,
            isolation_level="REPEATABLE READ",
            connect_args={
                "connect_timeout": 3,
                "options": (
                    "-c statement_timeout=5000 -c lock_timeout=3000 "
                    "-c default_transaction_read_only=on"
                ),
            },
        )
        self._sessions = sessionmaker(engine)
        self._embedding_settings = embedding_settings
        self._transport = transport

    async def search(self, question: str) -> tuple[RetrievedChunk, ...]:
        try:
            if not await asyncio.to_thread(self._has_published_chunks):
                return ()
            settings = self._embedding_settings or OllamaEmbeddingSettings()
            async with OllamaEmbeddings(settings, transport=self._transport) as ollama:
                embedding = await ollama.embed_question(question)
            return await asyncio.to_thread(
                self.search_embedded, question, embedding, settings.expected_digest
            )
        except SQLAlchemyError, EmbeddingError, ValidationError:
            raise RetrievalError() from None

    def search_embedded(
        self, question: str, embedding: tuple[float, ...], embedding_digest: str
    ) -> tuple[RetrievedChunk, ...]:
        """Run the database phase with a vector from the pinned question model."""
        _, chunks = self.search_embedded_with_candidates(
            question, embedding, embedding_digest
        )
        return chunks

    def search_embedded_with_candidates(
        self, question: str, embedding: tuple[float, ...], embedding_digest: str
    ) -> tuple[CandidateRanks, tuple[RetrievedChunk, ...]]:
        """Capture both candidate orders and the production results in one snapshot."""
        try:
            with self._sessions.begin() as session:
                _prepare_search(session, embedding_digest)
                vector_ids = tuple(
                    session.scalars(_VECTOR_CANDIDATES, {"embedding": embedding})
                )
                lexical_ids = tuple(
                    session.scalars(_LEXICAL_CANDIDATES, {"question": question})
                )
                scores: dict[UUID, float] = defaultdict(float)
                for branch in (vector_ids, lexical_ids):
                    for rank, chunk_id in enumerate(branch, 1):
                        scores[chunk_id] += 1 / (_RRF_K + rank)
                ordered_ids = sorted(scores, key=lambda key: (-scores[key], key))
                ranks = CandidateRanks(vector_ids, lexical_ids, tuple(ordered_ids))
                return ranks, _load_chunks(session, ordered_ids[:_RESULT_LIMIT])
        except SQLAlchemyError:
            raise RetrievalError() from None

    def explain_candidates(
        self, question: str, embedding: tuple[float, ...], embedding_digest: str
    ) -> dict[str, list[str]]:
        """Capture the production candidate plans for a verification fixture."""
        try:
            with self._sessions.begin() as session:
                _prepare_search(session, embedding_digest)
                return {
                    "vector": list(
                        session.scalars(_EXPLAIN_VECTOR, {"embedding": embedding})
                    ),
                    "lexical": list(
                        session.scalars(_EXPLAIN_LEXICAL, {"question": question})
                    ),
                }
        except SQLAlchemyError:
            raise RetrievalError() from None

    def _has_published_chunks(self) -> bool:
        with self._sessions.begin() as session:
            return session.execute(_HAS_PUBLISHED_CHUNKS).scalar_one()

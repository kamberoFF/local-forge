import asyncio
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from uuid import UUID

import httpx
from pydantic import ValidationError
from sqlalchemy import Text, Uuid, bindparam, create_engine, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql.elements import BindParameter, TextClause

from document_index_schema import PUBLISHED_CHUNKS, IndexContract, StoredChunk, Vector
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
_HAS_PUBLISHED_CHUNKS = text(f"SELECT EXISTS (SELECT 1 {PUBLISHED_CHUNKS})")
_DOCUMENT_IDS_PARAMETER = bindparam("document_ids", type_=ARRAY(Uuid()))
_SCOPE_IS_AVAILABLE = text(
    f"""
    SELECT NOT EXISTS (
        SELECT 1
        FROM unnest(:document_ids) AS selected(document_id)
        WHERE NOT EXISTS (
            SELECT 1
            {PUBLISHED_CHUNKS}
              AND chunk.document_id = selected.document_id
        )
    )
    """
).bindparams(_DOCUMENT_IDS_PARAMETER)
_SCOPED_PUBLISHED_CHUNKS = (
    PUBLISHED_CHUNKS + " AND chunk.document_id = ANY(:document_ids)"
)
# Keep the inner ordering to just the cosine operator so PostgreSQL can use HNSW.
_VECTOR_SQL = f"""
    SELECT chunk_id FROM (
        SELECT chunk.chunk_id, chunk.embedding <=> :embedding AS distance
        {{published_chunks}}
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
    {{published_chunks}}
      AND (SELECT terms FROM search) IS NOT NULL
      AND to_tsvector('simple', chunk.chunk_text) @@ (SELECT terms FROM search)
    ORDER BY ts_rank(to_tsvector('simple', chunk.chunk_text), (SELECT terms FROM search)) DESC,
             chunk.chunk_id
    LIMIT {_CANDIDATE_LIMIT}
"""
_EMBEDDING_PARAMETER = bindparam("embedding", type_=Vector(EMBEDDING_DIMENSIONS))
_QUESTION_PARAMETER = bindparam("question", type_=Text())


@cache
def _candidate_statements(
    *, scoped: bool, explain: bool = False
) -> tuple[TextClause, TextClause]:
    published_chunks = _SCOPED_PUBLISHED_CHUNKS if scoped else PUBLISHED_CHUNKS
    prefix = "EXPLAIN (ANALYZE, BUFFERS) " if explain else ""

    def query(sql: str, parameter: BindParameter) -> TextClause:
        statement = text(prefix + sql.format(published_chunks=published_chunks))
        if scoped:
            return statement.bindparams(parameter, _DOCUMENT_IDS_PARAMETER)
        return statement.bindparams(parameter)

    return query(_VECTOR_SQL, _EMBEDDING_PARAMETER), query(
        _LEXICAL_SQL, _QUESTION_PARAMETER
    )


type _CandidateQuery = tuple[TextClause, dict[str, object]]


def _candidate_queries(
    question: str,
    embedding: tuple[float, ...],
    document_ids: tuple[UUID, ...] | None,
    *,
    explain: bool = False,
) -> tuple[_CandidateQuery, _CandidateQuery]:
    vector, lexical = _candidate_statements(
        scoped=document_ids is not None, explain=explain
    )
    scope = {} if document_ids is None else {"document_ids": document_ids}
    return (vector, {"embedding": embedding, **scope}), (
        lexical,
        {"question": question, **scope},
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


class DocumentScopeUnavailable(Exception):
    """A selected PDF has no published chunks in the search snapshot."""


def _check_scope(session: Session, document_ids: tuple[UUID, ...]) -> None:
    if not session.scalar(_SCOPE_IS_AVAILABLE, {"document_ids": document_ids}):
        raise DocumentScopeUnavailable


def _prepare_search(
    session: Session, embedding_digest: str, document_ids: tuple[UUID, ...] | None
) -> None:
    if document_ids is not None:
        _check_scope(session, document_ids)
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

    async def search(
        self, question: str, *, document_ids: tuple[UUID, ...] | None = None
    ) -> tuple[RetrievedChunk, ...]:
        try:
            if not await asyncio.to_thread(self._has_published_chunks, document_ids):
                return ()
            settings = self._embedding_settings or OllamaEmbeddingSettings()
            async with OllamaEmbeddings(settings, transport=self._transport) as ollama:
                embedding = await ollama.embed_question(question)
            return await asyncio.to_thread(
                self.search_embedded,
                question,
                embedding,
                settings.expected_digest,
                document_ids=document_ids,
            )
        except SQLAlchemyError, EmbeddingError, ValidationError:
            raise RetrievalError() from None

    def search_embedded(
        self,
        question: str,
        embedding: tuple[float, ...],
        embedding_digest: str,
        *,
        document_ids: tuple[UUID, ...] | None = None,
    ) -> tuple[RetrievedChunk, ...]:
        """Run the database phase with a vector from the pinned question model."""
        _, chunks = self.search_embedded_with_candidates(
            question, embedding, embedding_digest, document_ids=document_ids
        )
        return chunks

    def search_embedded_with_candidates(
        self,
        question: str,
        embedding: tuple[float, ...],
        embedding_digest: str,
        *,
        document_ids: tuple[UUID, ...] | None = None,
    ) -> tuple[CandidateRanks, tuple[RetrievedChunk, ...]]:
        """Capture both candidate orders and the production results in one snapshot."""
        vector_query, lexical_query = _candidate_queries(
            question, embedding, document_ids
        )
        try:
            with self._sessions.begin() as session:
                _prepare_search(session, embedding_digest, document_ids)
                vector_ids = tuple(session.scalars(*vector_query))
                lexical_ids = tuple(session.scalars(*lexical_query))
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
        self,
        question: str,
        embedding: tuple[float, ...],
        embedding_digest: str,
        *,
        document_ids: tuple[UUID, ...] | None = None,
    ) -> dict[str, list[str]]:
        """Capture the production candidate plans for a verification fixture."""
        vector_query, lexical_query = _candidate_queries(
            question, embedding, document_ids, explain=True
        )
        try:
            with self._sessions.begin() as session:
                _prepare_search(session, embedding_digest, document_ids)
                return {
                    "vector": list(session.scalars(*vector_query)),
                    "lexical": list(session.scalars(*lexical_query)),
                }
        except SQLAlchemyError:
            raise RetrievalError() from None

    def _has_published_chunks(self, document_ids: tuple[UUID, ...] | None) -> bool:
        with self._sessions.begin() as session:
            if document_ids is not None:
                _check_scope(session, document_ids)
                return True
            return session.execute(_HAS_PUBLISHED_CHUNKS).scalar_one()

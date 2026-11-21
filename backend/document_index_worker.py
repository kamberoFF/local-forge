import asyncio
import logging
from datetime import timedelta

import httpx
from aio_pika.abc import AbstractConnection, AbstractIncomingMessage
from aio_pika.exceptions import AMQPError, ChannelInvalidStateError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from document_broker import connect_broker, publish_message
from document_chunking import chunk_document
from document_index_store import INTERRUPTED, IndexStore
from document_models import JobMessage, ProcessingStatus
from document_settings import IndexWorkerSettings
from document_store import DocumentStore
from ollama_embeddings import (
    MAX_EMBEDDING_BATCH_SIZE,
    EmbeddingError,
    OllamaEmbeddings,
    OllamaEmbeddingSettings,
)

WORK_QUEUE = "local-forge.documents.index"
_logger = logging.getLogger(__name__)


class _IndexingFailure(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


def _log_failure(message: JobMessage, code: str) -> None:
    _logger.warning(
        "Indexing attempt ended for document %s (dispatch %s, %s).",
        message.document_id,
        message.dispatch_id,
        code,
    )


async def _process_document(
    store: IndexStore,
    documents: DocumentStore,
    embeddings: OllamaEmbeddings,
    settings: OllamaEmbeddingSettings,
    message: JobMessage,
) -> None:
    # Every batch checks /api/tags before /api/embed, each with its own deadline.
    lease = timedelta(seconds=2 * settings.request_timeout + 30)
    if not await asyncio.to_thread(store.claim, message, lease):
        return

    digest = settings.expected_digest
    try:
        saved = await asyncio.to_thread(documents.get_extraction, message.document_id)
        if (
            saved is None
            or saved[0] != ProcessingStatus.COMPLETED
            or saved[1] is None
            or saved[1].document_id != message.document_id
        ):
            raise _IndexingFailure("indexing_invalid_extraction")
        chunks = await asyncio.to_thread(chunk_document, saved[1])
        if not await asyncio.to_thread(store.renew, message, lease):
            return
        if chunks:
            await embeddings.verify_model()
            compatible = await asyncio.to_thread(
                store.prepare_contract, message, digest
            )
            if compatible is None:
                return
            if not compatible:
                raise _IndexingFailure("indexing_model_contract_mismatch")

        vectors: list[tuple[float, ...]] = []
        for start in range(0, len(chunks), MAX_EMBEDDING_BATCH_SIZE):
            if not await asyncio.to_thread(store.renew, message, lease):
                return
            batch = chunks[start : start + MAX_EMBEDDING_BATCH_SIZE]
            vectors.extend(
                await embeddings.embed_batch([chunk.text for chunk in batch])
            )
        if not await asyncio.to_thread(store.renew, message, lease):
            return
        if chunks:
            await embeddings.verify_model()
        if await asyncio.to_thread(store.publish, message, chunks, vectors, digest):
            _logger.info(
                "Indexed document %s (dispatch %s, %d chunks).",
                message.document_id,
                message.dispatch_id,
                len(chunks),
            )
    except EmbeddingError as error:
        if await asyncio.to_thread(
            store.fail, message, error.code, retryable=error.retryable
        ):
            _log_failure(message, error.code)
    except (_IndexingFailure, ValidationError, UnicodeError) as error:
        code = (
            error.code
            if isinstance(error, _IndexingFailure)
            else "indexing_invalid_extraction"
        )
        if await asyncio.to_thread(store.fail, message, code, retryable=False):
            _log_failure(message, code)


async def _run_session(
    connection: AbstractConnection,
    store: IndexStore,
    documents: DocumentStore,
    embeddings: OllamaEmbeddings,
    settings: OllamaEmbeddingSettings,
) -> None:
    channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
    queue = await channel.declare_queue(WORK_QUEUE, durable=True, timeout=10)
    await channel.set_qos(prefetch_count=1, timeout=10)
    deliveries: asyncio.Queue[AbstractIncomingMessage] = asyncio.Queue()
    await queue.consume(deliveries.put, no_ack=False, timeout=10)
    _logger.info("Listening for indexing jobs.")

    while not channel.is_closed:
        expired = await asyncio.to_thread(store.recover_expired)
        if expired is not None:
            _log_failure(expired, INTERRUPTED)
        dispatch = await asyncio.to_thread(store.reserve_dispatch)
        if dispatch is not None:
            await publish_message(
                channel,
                WORK_QUEUE,
                dispatch.model_dump_json().encode(),
                str(dispatch.dispatch_id),
            )

        try:
            delivery = await asyncio.wait_for(deliveries.get(), timeout=0.5)
        except TimeoutError:
            continue
        try:
            message = JobMessage.model_validate_json(delivery.body)
        except ValidationError:
            _logger.warning(
                "Discarding malformed indexing delivery (invalid_job_message)."
            )
        else:
            await _process_document(store, documents, embeddings, settings, message)
        await delivery.ack()


async def run_worker(
    settings: IndexWorkerSettings,
    embedding_settings: OllamaEmbeddingSettings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    store = IndexStore(settings)
    documents = DocumentStore(settings)
    async with OllamaEmbeddings(embedding_settings, transport=transport) as embeddings:
        while True:
            try:
                async with await connect_broker(settings) as connection:
                    await _run_session(
                        connection, store, documents, embeddings, embedding_settings
                    )
            except (
                AMQPError,
                ChannelInvalidStateError,
                OSError,
                SQLAlchemyError,
            ) as error:
                _logger.warning(
                    "Indexing worker connection interrupted (%s). Retrying.",
                    type(error).__name__,
                )
            await asyncio.sleep(2)


async def _main() -> None:
    try:
        settings = IndexWorkerSettings()
        embedding_settings = OllamaEmbeddingSettings()
    except ValidationError:
        raise SystemExit("Invalid indexing worker settings.") from None
    await run_worker(settings, embedding_settings)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass

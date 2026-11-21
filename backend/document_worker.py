import asyncio
import logging
from datetime import timedelta

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractConnection, AbstractIncomingMessage
from aio_pika.exceptions import AMQPError, ChannelInvalidStateError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from document_models import (
    DeadLetter,
    ExtractedDocument,
    JobMessage,
    PdfErrorCode,
    PdfExtractionError,
    ProcessingError,
)
from document_settings import DocumentSettings, WorkerSettings
from document_storage import DocumentStorage, DocumentStorageError
from document_store import DocumentStore
from pdf_runner import PdfRunnerError, PdfRunnerUnavailable, run_pdf_extraction

WORK_QUEUE = "local-forge.documents.extract"
DEAD_LETTER_QUEUE = "local-forge.documents.dead"
_logger = logging.getLogger(__name__)


async def connect_broker(settings: WorkerSettings) -> AbstractConnection:
    return await aio_pika.connect(
        host=settings.rabbitmq_host,
        port=settings.rabbitmq_port,
        virtualhost=settings.rabbitmq_vhost,
        login=settings.rabbitmq_user,
        password=settings.rabbitmq_password.get_secret_value(),
        heartbeat=30,
        timeout=10,
    )


def _recover_upload(store: DocumentStore, storage: DocumentStorage) -> None:
    upload = store.reserve_upload_check()
    if upload is None:
        return
    document_id, byte_size = upload
    try:
        stored = storage.has_original(document_id, byte_size)
    except DocumentStorageError:
        _logger.warning("Could not verify the original for document %s.", document_id)
        return
    if stored:
        store.confirm_upload(document_id)
        _logger.info("Recovered upload for document %s.", document_id)


def process_document(
    store: DocumentStore,
    storage: DocumentStorage,
    settings: DocumentSettings,
    message: JobMessage,
) -> None:
    job = store.claim(
        message, timedelta(seconds=settings.extraction_timeout_seconds + 30)
    )
    if job is None:
        return

    outcome: ExtractedDocument | PdfErrorCode | ProcessingError
    try:
        data = storage.load(message.document_id, job.byte_size)
        outcome = run_pdf_extraction(
            data,
            document_id=message.document_id,
            filename=job.filename,
            limits=settings.limits,
            timeout_seconds=settings.extraction_timeout_seconds,
        )
    except PdfExtractionError as exc:
        outcome = exc.code
    except (DocumentStorageError, PdfRunnerError, PdfRunnerUnavailable) as exc:
        _logger.warning(
            "Extraction attempt failed for document %s (%s).",
            message.document_id,
            type(exc).__name__,
        )
        outcome = ProcessingError.UNAVAILABLE
    store.finish(message, outcome)


async def _publish(
    channel: AbstractChannel, queue: str, body: bytes, message_id: str | None = None
) -> None:
    await channel.default_exchange.publish(
        aio_pika.Message(
            body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=message_id,
        ),
        routing_key=queue,
        mandatory=True,
        timeout=10,
    )


async def _run_session(
    connection: AbstractConnection,
    store: DocumentStore,
    storage: DocumentStorage,
    settings: DocumentSettings,
) -> None:
    channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
    work = await channel.declare_queue(WORK_QUEUE, durable=True, timeout=10)
    await channel.declare_queue(DEAD_LETTER_QUEUE, durable=True, timeout=10)
    await channel.set_qos(prefetch_count=1, timeout=10)
    deliveries: asyncio.Queue[AbstractIncomingMessage] = asyncio.Queue()
    await work.consume(deliveries.put, no_ack=False, timeout=10)
    _logger.info("Listening for PDF processing jobs.")

    while not channel.is_closed:
        await asyncio.to_thread(_recover_upload, store, storage)
        await asyncio.to_thread(store.recover_expired)
        dispatch = await asyncio.to_thread(store.reserve_dispatch)
        if dispatch is not None:
            await _publish(
                channel,
                DEAD_LETTER_QUEUE if isinstance(dispatch, DeadLetter) else WORK_QUEUE,
                dispatch.model_dump_json().encode(),
                str(dispatch.dispatch_id),
            )
            if isinstance(dispatch, DeadLetter):
                await asyncio.to_thread(store.confirm_dead_letter, dispatch)

        try:
            delivery = await asyncio.wait_for(deliveries.get(), timeout=0.5)
        except TimeoutError:
            continue
        try:
            message = JobMessage.model_validate_json(delivery.body)
        except ValidationError:
            _logger.warning("Dead-lettering a malformed PDF job message.")
            await _publish(
                channel, DEAD_LETTER_QUEUE, b'{"error_code":"invalid_job_message"}'
            )
        else:
            await asyncio.to_thread(process_document, store, storage, settings, message)
        await delivery.ack()


async def _run_worker() -> None:
    settings = WorkerSettings()
    documents = DocumentSettings()
    store = DocumentStore(settings)
    storage = DocumentStorage(settings)
    while True:
        try:
            await asyncio.to_thread(_recover_upload, store, storage)
            async with await connect_broker(settings) as connection:
                await _run_session(connection, store, storage, documents)
        except (AMQPError, ChannelInvalidStateError, OSError, SQLAlchemyError) as exc:
            _logger.warning(
                "Worker connection interrupted (%s). Retrying.", type(exc).__name__
            )
        await asyncio.sleep(2)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_run_worker())
    except KeyboardInterrupt:
        pass

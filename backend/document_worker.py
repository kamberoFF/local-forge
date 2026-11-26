import asyncio
import logging
from datetime import timedelta

from aio_pika.abc import AbstractConnection, AbstractIncomingMessage
from aio_pika.exceptions import AMQPError, ChannelInvalidStateError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from document_broker import connect_broker as connect_broker
from document_broker import publish_message
from document_lifecycle import DocumentLifecycle, LifecycleService
from document_metrics import MetricsSettings, open_document_metrics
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
from document_store import DocumentStore, UploadClosed
from pdf_runner import PdfRunnerError, PdfRunnerUnavailable, run_pdf_extraction

WORK_QUEUE = "local-forge.documents.extract"
DEAD_LETTER_QUEUE = "local-forge.documents.dead"
_logger = logging.getLogger(__name__)


def _recover_upload(
    store: DocumentStore, storage: DocumentStorage, lifecycle: DocumentLifecycle
) -> None:
    upload = store.reserve_upload_check()
    if upload is None:
        return
    document_id, byte_size = upload
    try:
        if storage.has_original(document_id, byte_size):
            store.confirm_upload(document_id)
    except UploadClosed:
        return
    except DocumentStorageError:
        lifecycle.upload_unavailable(document_id)
    except SQLAlchemyError:
        lifecycle.upload_unavailable(document_id)
        raise


def _cleanup_original(store: DocumentStore, storage: DocumentStorage) -> bool:
    lease = store.reserve_cleanup()
    if lease is None:
        return False
    try:
        storage.remove_original(lease.document_id)
    except DocumentStorageError:
        store.retry_cleanup(lease)
    else:
        store.complete_cleanup(lease)
    return True


async def _run_cleanup(store: DocumentStore, storage: DocumentStorage) -> None:
    while True:
        try:
            if await asyncio.to_thread(_cleanup_original, store, storage):
                continue
        except SQLAlchemyError:
            _logger.warning("Original cleanup database unavailable. Retrying.")
        await asyncio.sleep(1)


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
    except DocumentStorageError, PdfRunnerError, PdfRunnerUnavailable:
        outcome = ProcessingError.UNAVAILABLE
    store.finish(message, outcome)


async def _run_session(
    connection: AbstractConnection,
    store: DocumentStore,
    storage: DocumentStorage,
    settings: DocumentSettings,
    lifecycle: DocumentLifecycle,
) -> None:
    channel = await connection.channel(publisher_confirms=True, on_return_raises=True)
    work = await channel.declare_queue(WORK_QUEUE, durable=True, timeout=10)
    await channel.declare_queue(DEAD_LETTER_QUEUE, durable=True, timeout=10)
    await channel.set_qos(prefetch_count=1, timeout=10)
    deliveries: asyncio.Queue[AbstractIncomingMessage] = asyncio.Queue()
    await work.consume(deliveries.put, no_ack=False, timeout=10)
    _logger.info("Listening for PDF processing jobs.")

    while not channel.is_closed:
        await asyncio.to_thread(_recover_upload, store, storage, lifecycle)
        await asyncio.to_thread(store.recover_expired)
        dispatch = await asyncio.to_thread(store.reserve_dispatch)
        if dispatch is not None:
            await publish_message(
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
            lifecycle.invalid_job_message()
            await publish_message(
                channel, DEAD_LETTER_QUEUE, b'{"error_code":"invalid_job_message"}'
            )
        else:
            await asyncio.to_thread(process_document, store, storage, settings, message)
        await delivery.ack()


async def _run_extraction(
    store: DocumentStore,
    storage: DocumentStorage,
    settings: WorkerSettings,
    documents: DocumentSettings,
    lifecycle: DocumentLifecycle,
) -> None:
    while True:
        try:
            await asyncio.to_thread(_recover_upload, store, storage, lifecycle)
            async with await connect_broker(settings) as connection:
                await _run_session(connection, store, storage, documents, lifecycle)
        except (
            AMQPError,
            ChannelInvalidStateError,
            OSError,
            SQLAlchemyError,
        ) as exc:
            _logger.warning(
                "Worker connection interrupted (%s). Retrying.", type(exc).__name__
            )
        await asyncio.sleep(2)


async def _run_worker() -> None:
    settings = WorkerSettings()
    documents = DocumentSettings()
    with open_document_metrics(LifecycleService.WORKER, MetricsSettings()) as metrics:
        lifecycle = DocumentLifecycle(
            LifecycleService.WORKER,
            observe_transition=metrics.observe_transition
            if metrics is not None
            else None,
        )
        store = DocumentStore(settings, lifecycle=lifecycle)
        storage = DocumentStorage(settings)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(_run_cleanup(store, storage))
            tasks.create_task(
                _run_extraction(store, storage, settings, documents, lifecycle)
            )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_run_worker())
    except KeyboardInterrupt:
        pass

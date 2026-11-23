from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import cache

from fastapi import FastAPI

from chat import router as chat_router
from document_answers import router as document_answers_router
from document_backlog import BacklogSettings, open_backlog_observer
from document_lifecycle import DocumentLifecycle, LifecycleService
from document_metrics import MetricsSettings, open_document_metrics
from document_settings import DatabaseSettings, DocumentSettings
from document_store import DocumentStore
from documents import create_documents_router
from ingestion import create_ingestion_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[dict[str, object]]:
    with open_document_metrics(LifecycleService.API, MetricsSettings()) as metrics:
        if metrics is None:
            yield {}
            return

        lifecycle = DocumentLifecycle(
            LifecycleService.API, observe_transition=metrics.observe_transition
        )

        @cache
        def get_ingestion_store() -> DocumentStore:
            return DocumentStore(DatabaseSettings(), lifecycle=lifecycle)

        with open_backlog_observer(metrics.meter, BacklogSettings()):
            yield {
                "document_metrics": metrics,
                "get_ingestion_store": get_ingestion_store,
            }


app = FastAPI(title="Local Forge", lifespan=lifespan)
app.include_router(chat_router)
app.include_router(document_answers_router)
document_settings = DocumentSettings()
app.include_router(create_documents_router(document_settings))
app.include_router(create_ingestion_router(document_settings))


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/")
async def read_root():
    return {"Hello": "World"}


@app.get("/items/{item_id}")
async def read_item(item_id: int, q: str | None = None):
    return {"item_id": item_id, "q": q}

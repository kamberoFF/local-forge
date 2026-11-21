"""Report stored PDF keys with no matching document, without changing either service."""

import sys
from collections.abc import Iterator
from itertools import batched
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from document_settings import IngestionSettings
from document_storage import DocumentStorage, DocumentStorageError
from document_store import DocumentStore

BATCH_SIZE = 200


def _candidate_ids(keys: Iterator[str]) -> Iterator[UUID]:
    for key in keys:
        if not key.endswith(".pdf"):
            continue
        try:
            document_id = UUID(key.removesuffix(".pdf"))
        except ValueError:
            continue
        if key == f"{document_id}.pdf":
            yield document_id


def main() -> int:
    try:
        settings = IngestionSettings()
        storage = DocumentStorage(settings)
        store = DocumentStore(settings)
        for ids in batched(_candidate_ids(storage.list_keys()), BATCH_SIZE):
            existing = store.existing_document_ids(ids)
            for document_id in ids:
                if document_id not in existing:
                    print(f"{document_id}.pdf", flush=True)
    except KeyboardInterrupt:
        print("Originals audit interrupted. Any output is incomplete.", file=sys.stderr)
        return 130
    except DocumentStorageError, SQLAlchemyError, ValidationError, ValueError:
        print(
            "Originals audit could not finish. Any output is incomplete.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

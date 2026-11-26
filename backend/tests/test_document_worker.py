import json
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from document_lifecycle import DocumentLifecycle, LifecycleService
from document_store import UploadClosed
from document_worker import _recover_upload


def test_worker_logs_document_id_when_confirmation_stays_retryable(capsys):
    document_id = uuid4()
    sentinel = "sensitive-database-detail"

    class Store:
        def reserve_upload_check(self):
            return document_id, 100

        def confirm_upload(self, candidate_id):
            raise SQLAlchemyError(sentinel)

    class Storage:
        def has_original(self, candidate_id, byte_size):
            return True

    with pytest.raises(SQLAlchemyError, match=sentinel):
        _recover_upload(Store(), Storage(), DocumentLifecycle(LifecycleService.WORKER))

    log = capsys.readouterr().err
    assert sentinel not in log
    (record,) = map(json.loads, log.splitlines())
    assert record["event"] == record["error_code"] == "upload_unavailable"
    assert record["service"] == "extraction_worker"
    assert record["document_id"] == str(document_id)


def test_worker_ignores_a_recovery_check_closed_by_deletion():
    document_id = uuid4()

    class Store:
        def reserve_upload_check(self):
            return document_id, 100

        def confirm_upload(self, candidate_id):
            assert candidate_id == document_id
            raise UploadClosed

    class Storage:
        def has_original(self, candidate_id, byte_size):
            return candidate_id == document_id and byte_size == 100

    _recover_upload(Store(), Storage(), DocumentLifecycle(LifecycleService.WORKER))

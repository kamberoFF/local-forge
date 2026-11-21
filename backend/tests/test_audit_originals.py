from uuid import uuid4

import audit_originals
from document_storage import DocumentStorageError


def test_cli_reports_partial_output_when_listing_is_interrupted(monkeypatch, capsys):
    orphan = uuid4()
    protected = uuid4()

    class Storage:
        def list_keys(self):
            yield f"{orphan}.pdf"
            yield f"{protected}.pdf"
            yield f"{orphan}.PDF"
            yield f"unrelated/{orphan}.pdf"
            raise DocumentStorageError("Sensitive service details")

    class Store:
        def existing_document_ids(self, ids):
            return {protected}.intersection(ids)

    monkeypatch.setattr(audit_originals, "IngestionSettings", lambda: None)
    monkeypatch.setattr(audit_originals, "DocumentStorage", lambda _: Storage())
    monkeypatch.setattr(audit_originals, "DocumentStore", lambda _: Store())
    monkeypatch.setattr(audit_originals, "BATCH_SIZE", 2)

    assert audit_originals.main() == 1
    output = capsys.readouterr()
    assert output.out == f"{orphan}.pdf\n"
    assert "incomplete" in output.err
    assert "Sensitive" not in output.err

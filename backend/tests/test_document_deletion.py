from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from main import app


@pytest.mark.parametrize("origin", ["http://outside.invalid", "null"])
def test_foreign_origins_cannot_delete_documents(origin):
    with TestClient(app) as client:
        response = client.delete(
            f"/api/documents/{uuid4()}", headers={"Origin": origin}
        )

    assert response.status_code == 403
    assert response.json() == {"detail": "Document deletion requires the same origin."}

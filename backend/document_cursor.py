from __future__ import annotations

from base64 import b64decode, urlsafe_b64encode
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict


class DocumentCursor(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    uploaded_at: AwareDatetime | None
    document_id: UUID

    def encode(self) -> str:
        return urlsafe_b64encode(self.model_dump_json().encode()).decode().rstrip("=")

    @classmethod
    def decode(cls, cursor: str) -> DocumentCursor:
        data = b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        )
        return cls.model_validate_json(data)

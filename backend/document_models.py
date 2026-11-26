from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    computed_field,
)


class PdfLimits(BaseModel):
    max_upload_bytes: PositiveInt = 10 * 1024 * 1024
    max_pages: PositiveInt = 200
    max_output_text_bytes: PositiveInt = 2 * 1024 * 1024


class PdfMetadata(BaseModel):
    format: str | None = None
    encryption: str | None = None
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    keywords: str | None = None
    creator: str | None = None
    producer: str | None = None
    creation_date: str | None = Field(
        default=None, validation_alias=AliasChoices("creation_date", "creationDate")
    )
    modification_date: str | None = Field(
        default=None, validation_alias=AliasChoices("modification_date", "modDate")
    )
    trapped: str | None = None


class ExtractedPage(BaseModel):
    page_number: PositiveInt
    text: str


class ExtractedDocument(BaseModel):
    document_id: UUID
    filename: str | None
    byte_size: PositiveInt
    metadata: PdfMetadata
    pages: tuple[ExtractedPage, ...] = Field(min_length=1)

    @computed_field
    @property
    def page_count(self) -> int:
        return len(self.pages)


class PdfErrorCode(StrEnum):
    EMPTY = "empty"
    NON_PDF = "non_pdf"
    INVALID = "invalid"
    PASSWORD_REQUIRED = "password_required"
    UPLOAD_TOO_LARGE = "upload_too_large"
    TOO_MANY_PAGES = "too_many_pages"
    OUTPUT_TOO_LARGE = "output_too_large"


class PdfExtractionError(Exception):
    def __init__(self, code: PdfErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


class ProcessingStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class ProcessingError(StrEnum):
    UNAVAILABLE = "processing_unavailable"
    INTERRUPTED = "processing_interrupted"


class DocumentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    filename: str | None
    byte_size: int
    status: ProcessingStatus
    attempts: int
    page_count: int | None
    error_code: PdfErrorCode | ProcessingError | None


class DocumentIndexSummary(BaseModel):
    status: Literal["pending", "processing", "failed", "ready", "no_text"]
    attempts: int
    failure_token: UUID | None = None


class DocumentRead(DocumentSummary):
    index: DocumentIndexSummary | None = None


class FailedDocumentStatus(DocumentRead):
    status: Literal[ProcessingStatus.FAILED]
    error_code: PdfErrorCode | ProcessingError
    failure_token: UUID
    failure_notification_confirmed: bool


class DocumentPage(BaseModel):
    items: list[DocumentRead]
    next_cursor: str | None


class LibraryReadiness(BaseModel):
    status: Literal["empty", "preparing", "needs_attention", "ready"]


class UploadAttemptPending(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["pending"]


class UploadAttemptAccepted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["accepted"]
    document_id: UUID


class UploadAttemptAbsent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["absent"]


UploadAttempt = Annotated[
    UploadAttemptPending | UploadAttemptAccepted | UploadAttemptAbsent,
    Field(discriminator="status"),
]


class DocumentDeletionPending(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["pending"]


class ReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    failure_token: UUID


class JobMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    document_id: UUID
    dispatch_id: UUID


class DeadLetter(JobMessage):
    attempts: int
    error_code: PdfErrorCode | ProcessingError

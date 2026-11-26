import json
from typing import Annotated, Literal, Self

from fastapi import HTTPException, Request
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

MAX_BODY_BYTES = 8 * 1024
MAX_HISTORY_MESSAGES = 4
MAX_QUESTION_BYTES = 768
MAX_PROMPT_BYTES = 4096


def _bounded_text(text: str, limit: int) -> str:
    if "\0" in text or len(text.encode()) > limit:
        raise ValueError("Invalid conversation text")
    return text


def _question_size(text: str) -> str:
    return _bounded_text(text, MAX_QUESTION_BYTES)


def _prompt_size(text: str) -> str:
    return _bounded_text(text, MAX_PROMPT_BYTES)


NonemptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
QuestionText = Annotated[
    NonemptyText,
    AfterValidator(_question_size),
    Field(description=f"Up to {MAX_QUESTION_BYTES} UTF-8 bytes."),
]
PromptText = Annotated[
    NonemptyText,
    AfterValidator(_prompt_size),
    Field(description=f"Up to {MAX_PROMPT_BYTES} UTF-8 bytes."),
]


class HistoryMessage(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    role: Literal["user", "assistant"]
    content: QuestionText


class ConversationRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    history: list[HistoryMessage] = Field(
        default_factory=list,
        max_length=MAX_HISTORY_MESSAGES,
        description="Complete user and assistant pairs in chronological order.",
    )

    @model_validator(mode="after")
    def history_is_paired(self) -> Self:
        roles = [message.role for message in self.history]
        if roles != ["user", "assistant"] * (len(roles) // 2):
            raise ValueError("History must contain complete turns")
        return self

    @classmethod
    async def read(cls, request: Request, invalid_detail: str) -> Self:
        try:
            return cls.model_validate(
                json.loads(
                    (await request.body()).decode(), object_pairs_hook=_unique_keys
                )
            )
        except ValueError, RecursionError:
            raise HTTPException(status_code=422, detail=invalid_detail) from None

    @classmethod
    def openapi_body(cls) -> dict[str, object]:
        schema = cls.model_json_schema()
        history_message = schema.pop("$defs")["HistoryMessage"]
        schema["properties"]["history"]["items"] = history_message
        return {
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": schema}},
            }
        }


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate request field")
    return fields

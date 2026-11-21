import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, StringConstraints

from ollama_service import OllamaChat, OllamaError, get_ollama_chat

router = APIRouter()


class ChatRequest(BaseModel):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


async def _chat_events(reply: AsyncIterator[str]) -> AsyncIterator[str]:
    try:
        async for text in reply:
            yield json.dumps({"type": "delta", "text": text}) + "\n"
    except OllamaError as exc:
        yield json.dumps({"type": "error", "message": str(exc)}) + "\n"
    else:
        yield '{"type":"done"}\n'


@router.post(
    "/api/chat",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Newline-delimited JSON chat events",
            "content": {"application/x-ndjson": {"schema": {"type": "string"}}},
        },
        502: {"description": "Ollama did not accept the chat request"},
    },
)
async def chat(
    request: ChatRequest,
    ollama: Annotated[OllamaChat, Depends(get_ollama_chat, scope="request")],
) -> StreamingResponse:
    try:
        reply = await ollama.open_reply(request.prompt)
    except OllamaError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return StreamingResponse(_chat_events(reply), media_type="application/x-ndjson")

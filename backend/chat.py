import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, StringConstraints
from starlette.types import Receive, Scope, Send

from disconnect_response import DisconnectResponse
from ollama_service import OllamaChat, OllamaError, get_ollama_chat

router = APIRouter()


class ChatRequest(BaseModel):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


async def _chat_events(reply: AsyncIterator[str]) -> AsyncGenerator[str]:
    try:
        async for text in reply:
            yield json.dumps({"type": "delta", "text": text}) + "\n"
    except OllamaError as exc:
        yield json.dumps({"type": "error", "message": str(exc)}) + "\n"
    else:
        yield '{"type":"done"}\n'


class _ChatResponse(DisconnectResponse):
    def __init__(self, prompt: str, ollama: OllamaChat) -> None:
        super().__init__(iter(()), media_type="application/x-ndjson")
        self.prompt = prompt
        self.ollama = ollama

    async def respond(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            reply = await self.ollama.open_reply(self.prompt)
        except OllamaError as exc:
            response = JSONResponse({"detail": str(exc)}, status_code=502)
            await response(scope, receive, send)
            return
        async with aclosing(_chat_events(reply)) as events:
            self.body_iterator = events
            await self.stream_response(send)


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
    return _ChatResponse(request.prompt, ollama)

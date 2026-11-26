import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from typing import Annotated

import anyio
import httpx
from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    TypeAdapter,
    ValidationError,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from ndjson import NdjsonLimitError, bounded_records
from ollama_config import DEFAULT_OLLAMA_ORIGIN, LoopbackOllamaOrigin

_DEFAULT_CHAT_MODEL = "qwen3:4b"
# Its Ollama template otherwise opens a thinking block even with think disabled.
_QWEN3_JSON_PREFIX = '{"type":'


class OllamaSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OLLAMA_", hide_input_in_errors=True)

    base_url: LoopbackOllamaOrigin = DEFAULT_OLLAMA_ORIGIN
    model: Annotated[str, Field(min_length=1)] = _DEFAULT_CHAT_MODEL
    read_timeout: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 120.0


class OllamaError(Exception):
    pass


class _CitedOllamaSettings(OllamaSettings):
    generation_timeout: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 120.0


class _Message(BaseModel):
    content: str


class _Chunk(BaseModel):
    done: StrictBool
    message: _Message | None = None


class _CitedChunk(_Chunk):
    done_reason: str | None = None


class _ErrorChunk(BaseModel):
    error: str


_chunk_adapter = TypeAdapter(_ErrorChunk | _Chunk)
_cited_chunk_adapter = TypeAdapter(_ErrorChunk | _CitedChunk)


class OllamaChat:
    def __init__(
        self, client: httpx.AsyncClient, model: str, resources: AsyncExitStack
    ) -> None:
        self.client = client
        self.model = model
        self.resources = resources

    async def open_reply(
        self, system_prompt: str, user_prompt: str
    ) -> AsyncIterator[str]:
        response = await self._open_chat(
            {
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                # Qwen's template opens a thinking block even when think is false.
                # Let Ollama separate that block so only answer content reaches the client.
                "think": self.model == _DEFAULT_CHAT_MODEL,
                "options": {"num_ctx": 8192},
            }
        )
        return self._read_reply(_response_records(response), adapter=_chunk_adapter)

    async def _open_chat(self, options: dict[str, object]) -> httpx.Response:
        try:
            response = await self.resources.enter_async_context(
                self.client.stream(
                    "POST",
                    "api/chat",
                    json={
                        "model": self.model,
                        "stream": True,
                        **options,
                    },
                )
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise OllamaError(f"Pull the Ollama model {self.model} first.") from exc
            raise OllamaError("Ollama rejected the chat request.") from exc
        except httpx.RequestError as exc:
            raise OllamaError(
                "Could not reach Ollama. Check that it is running."
            ) from exc
        return response

    async def _read_reply(
        self,
        records: AsyncIterator[bytes | str],
        *,
        adapter: TypeAdapter[_ErrorChunk | _Chunk]
        | TypeAdapter[_ErrorChunk | _CitedChunk],
        deadline: float | None = None,
        prefix: str = "",
    ) -> AsyncIterator[str]:
        if prefix:
            yield prefix
        try:
            while True:
                if deadline is None:
                    line = await anext(records, None)
                else:
                    if asyncio.get_running_loop().time() >= deadline:
                        raise TimeoutError
                    async with asyncio.timeout_at(deadline):
                        line = await anext(records, None)
                if line is None:
                    break
                if not line.strip():
                    continue
                chunk = adapter.validate_json(line)
                if isinstance(chunk, _ErrorChunk):
                    raise OllamaError("Ollama could not finish generating the reply.")
                if chunk.message and chunk.message.content:
                    yield chunk.message.content
                if chunk.done:
                    if isinstance(chunk, _CitedChunk) and chunk.done_reason not in {
                        None,
                        "stop",
                    }:
                        raise OllamaError(
                            "Ollama stopped before completing the answer."
                        )
                    return
        except (ValidationError, NdjsonLimitError) as exc:
            raise OllamaError("Ollama returned an invalid chat response.") from exc
        except (httpx.RequestError, TimeoutError) as exc:
            raise OllamaError(
                "The Ollama connection ended before the reply finished."
            ) from exc
        raise OllamaError("The Ollama connection ended before the reply finished.")


@asynccontextmanager
async def open_ollama_chat() -> AsyncIterator[OllamaChat]:
    try:
        settings = OllamaSettings()
    except ValidationError:
        raise OllamaError("Could not configure local Ollama.") from None
    resources = AsyncExitStack()
    try:
        client = await resources.enter_async_context(_local_client(settings))
        yield OllamaChat(client, settings.model, resources)
    finally:
        with anyio.CancelScope(shield=True):
            await resources.aclose()


def _local_client(
    settings: OllamaSettings, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=str(settings.base_url),
        timeout=httpx.Timeout(5.0, read=settings.read_timeout),
        headers={"Accept-Encoding": "identity"},
        trust_env=False,
        follow_redirects=False,
        transport=transport,
    )


def _response_records(response: httpx.Response) -> AsyncIterator[bytes]:
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise OllamaError("Ollama returned an unsupported content encoding.")
    return bounded_records(
        response.aiter_bytes(), record_limit=16 * 1024, stream_limit=512 * 1024
    )


def open_cited_reply(
    system_prompt: str,
    user_prompt: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AbstractAsyncContextManager[AsyncIterator[str]]:
    return _open_document_reply(system_prompt, user_prompt, transport=transport)


def open_resolution_reply(
    system_prompt: str,
    user_prompt: str,
    schema: dict[str, object],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AbstractAsyncContextManager[AsyncIterator[str]]:
    return _open_document_reply(
        system_prompt, user_prompt, schema=schema, transport=transport
    )


@asynccontextmanager
async def _open_document_reply(
    system_prompt: str,
    user_prompt: str,
    *,
    schema: dict[str, object] | None = None,
    transport: httpx.AsyncBaseTransport | None,
) -> AsyncIterator[AsyncIterator[str]]:
    resources = AsyncExitStack()
    try:
        settings = _CitedOllamaSettings()
        deadline = asyncio.get_running_loop().time() + settings.generation_timeout
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        options: dict[str, object] = {
            "num_ctx": 8192,
            "num_predict": 768,
            "temperature": 0,
        }
        payload: dict[str, object] = {"messages": messages, "options": options}
        prefix = ""
        if schema is not None:
            payload.update(format=schema, think=False)
        elif settings.model == _DEFAULT_CHAT_MODEL:
            prefix = _QWEN3_JSON_PREFIX
            messages.append({"role": "assistant", "content": prefix})
            payload["think"] = False
            # Qwen3 can start reasoning after a complete JSON record. Keep the model's
            # usual chat delimiters because the request overrides its stop list.
            options["stop"] = ["<|im_start|>", "<|im_end|>", "\n<think>"]

        async with asyncio.timeout_at(deadline):
            client = await resources.enter_async_context(
                _local_client(settings, transport)
            )
            chat = OllamaChat(client, settings.model, resources)
            response = await chat._open_chat(payload)
        yield chat._read_reply(
            _response_records(response),
            adapter=_cited_chunk_adapter,
            deadline=deadline,
            prefix=prefix,
        )
    except ValidationError, TimeoutError:
        raise OllamaError("Ollama could not start generating the answer.") from None
    finally:
        with anyio.CancelScope(shield=True):
            await resources.aclose()

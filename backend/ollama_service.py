from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack
from typing import Annotated

import httpx
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    Field,
    StrictBool,
    TypeAdapter,
    ValidationError,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class OllamaSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OLLAMA_")

    base_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:11434")
    model: Annotated[str, Field(min_length=1)] = "qwen3:4b"
    read_timeout: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 120.0


class OllamaError(Exception):
    pass


class _Message(BaseModel):
    content: str


class _Chunk(BaseModel):
    done: StrictBool
    message: _Message | None = None


class _ErrorChunk(BaseModel):
    error: str


_chunk_adapter = TypeAdapter(_ErrorChunk | _Chunk)


class OllamaChat:
    def __init__(
        self, client: httpx.AsyncClient, model: str, resources: AsyncExitStack
    ) -> None:
        self.client = client
        self.model = model
        self.resources = resources

    async def open_reply(self, prompt: str) -> AsyncIterator[str]:
        try:
            response = await self.resources.enter_async_context(
                self.client.stream(
                    "POST",
                    "api/chat",
                    json={
                        "model": self.model,
                        "messages": [{"role": "user", "content": prompt}],
                        "stream": True,
                        "think": False,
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
        return self._read_reply(response)

    async def _read_reply(self, response: httpx.Response) -> AsyncIterator[str]:
        try:
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                chunk = _chunk_adapter.validate_json(line)
                if isinstance(chunk, _ErrorChunk):
                    raise OllamaError("Ollama could not finish generating the reply.")
                if chunk.message and chunk.message.content:
                    yield chunk.message.content
                if chunk.done:
                    return
        except ValidationError as exc:
            raise OllamaError("Ollama returned an invalid chat response.") from exc
        except httpx.RequestError as exc:
            raise OllamaError(
                "The Ollama connection ended before the reply finished."
            ) from exc
        raise OllamaError("The Ollama connection ended before the reply finished.")


async def get_ollama_chat() -> AsyncGenerator[OllamaChat]:
    settings = OllamaSettings()
    timeout = httpx.Timeout(5.0, read=settings.read_timeout)
    async with AsyncExitStack() as resources:
        client = await resources.enter_async_context(
            httpx.AsyncClient(base_url=str(settings.base_url), timeout=timeout)
        )
        yield OllamaChat(client, settings.model, resources)

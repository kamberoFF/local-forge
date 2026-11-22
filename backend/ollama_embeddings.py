import asyncio
import math
import struct
from collections.abc import Sequence
from enum import StrEnum
from types import TracebackType
from typing import Annotated, Self

import httpx
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

EMBEDDING_MODEL = "embeddinggemma:300m"
EMBEDDING_DIMENSIONS = 768
MAX_EMBEDDING_BATCH_SIZE = 16
_FLOAT32_VECTOR = struct.Struct(f"<{EMBEDDING_DIMENSIONS}f")


class OllamaEmbeddingSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OLLAMA_EMBEDDING_", frozen=True, hide_input_in_errors=True
    )

    base_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:11434")
    expected_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] = (
        "85462619ee721b466c5927d109d4cb765861907d5417b9109caebc4e614679f1"
    )
    request_timeout: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 60.0

    @field_validator("base_url")
    @classmethod
    def local_ollama_url(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if (
            url.host not in {"127.0.0.1", "localhost", "[::1]"}
            or url.username is not None
            or url.password is not None
            or url.path not in {None, "/"}
            or url.query is not None
            or url.fragment is not None
        ):
            raise ValueError("Embedding Ollama URL must be a loopback origin")
        return url


class EmbeddingErrorCode(StrEnum):
    TIMEOUT = "embedding_timeout"
    UNAVAILABLE = "embedding_unavailable"
    MODEL_MISMATCH = "embedding_model_mismatch"
    INPUT_REJECTED = "embedding_input_rejected"
    INVALID_RESPONSE = "embedding_invalid_response"


class EmbeddingError(Exception):
    def __init__(self, code: EmbeddingErrorCode) -> None:
        super().__init__(code.value)
        self.code = code

    @property
    def retryable(self) -> bool:
        return self.code in {EmbeddingErrorCode.TIMEOUT, EmbeddingErrorCode.UNAVAILABLE}


class _InstalledModel(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str
    digest: str


class _InstalledModels(BaseModel):
    models: list[_InstalledModel]


class _EmbeddingResponse(BaseModel):
    model_config = ConfigDict(strict=True)

    model: str
    embeddings: list[list[int | float]]


class OllamaEmbeddings:
    def __init__(
        self,
        settings: OllamaEmbeddingSettings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings or OllamaEmbeddingSettings()
        self._client = httpx.AsyncClient(
            base_url=str(self._settings.base_url),
            timeout=self._settings.request_timeout,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._client.__aexit__(exc_type, exc_value, traceback)

    async def verify_model(self) -> None:
        """Check the installed model pin again before publishing a nonempty result."""
        installed = await self._request("GET", "api/tags", _InstalledModels)
        if not any(
            model.name == EMBEDDING_MODEL
            and model.digest == self._settings.expected_digest
            for model in installed.models
        ):
            raise EmbeddingError(EmbeddingErrorCode.MODEL_MISMATCH)

    async def embed_batch(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        """Embed one batch of chunk texts in input order at storage precision."""
        if not texts:
            return []
        if len(texts) > MAX_EMBEDDING_BATCH_SIZE:
            raise EmbeddingError(EmbeddingErrorCode.INPUT_REJECTED)
        inputs = [f"title: none | text: {text}" for text in texts]
        return await self._embed(inputs)

    async def embed_question(self, question: str) -> tuple[float, ...]:
        """Embed one question for search at storage precision."""
        (vector,) = await self._embed([f"task: search result | query: {question}"])
        await self.verify_model()
        return vector

    async def _embed(self, inputs: list[str]) -> list[tuple[float, ...]]:
        await self.verify_model()
        result = await self._request(
            "POST",
            "api/embed",
            _EmbeddingResponse,
            payload={
                "model": EMBEDDING_MODEL,
                "input": inputs,
                "dimensions": EMBEDDING_DIMENSIONS,
                "truncate": False,
            },
        )
        if result.model != EMBEDDING_MODEL:
            raise EmbeddingError(EmbeddingErrorCode.MODEL_MISMATCH)
        if len(result.embeddings) != len(inputs):
            raise EmbeddingError(EmbeddingErrorCode.INVALID_RESPONSE)
        return [_storage_vector(vector) for vector in result.embeddings]

    async def _request[ResponseModel: BaseModel](
        self,
        method: str,
        path: str,
        response_model: type[ResponseModel],
        *,
        payload: dict[str, object] | None = None,
    ) -> ResponseModel:
        try:
            async with asyncio.timeout(self._settings.request_timeout):
                response = await self._client.request(method, path, json=payload)
        except TimeoutError, httpx.TimeoutException:
            raise EmbeddingError(EmbeddingErrorCode.TIMEOUT) from None
        except httpx.DecodingError:
            raise EmbeddingError(EmbeddingErrorCode.INVALID_RESPONSE) from None
        except httpx.RequestError:
            raise EmbeddingError(EmbeddingErrorCode.UNAVAILABLE) from None

        if response.is_server_error or response.status_code in {408, 429}:
            raise EmbeddingError(EmbeddingErrorCode.UNAVAILABLE)
        if method == "POST" and response.is_client_error:
            if response.status_code == 404:
                raise EmbeddingError(EmbeddingErrorCode.MODEL_MISMATCH)
            raise EmbeddingError(EmbeddingErrorCode.INPUT_REJECTED)
        if not response.is_success:
            raise EmbeddingError(EmbeddingErrorCode.INVALID_RESPONSE)
        try:
            return response_model.model_validate_json(response.content)
        except ValidationError:
            raise EmbeddingError(EmbeddingErrorCode.INVALID_RESPONSE) from None


def _storage_vector(values: list[int | float]) -> tuple[float, ...]:
    if len(values) != EMBEDDING_DIMENSIONS:
        raise EmbeddingError(EmbeddingErrorCode.INVALID_RESPONSE)
    try:
        vector = _FLOAT32_VECTOR.unpack(_FLOAT32_VECTOR.pack(*values))
    except OverflowError, struct.error:
        raise EmbeddingError(EmbeddingErrorCode.INVALID_RESPONSE) from None
    if not all(map(math.isfinite, vector)) or not any(vector):
        raise EmbeddingError(EmbeddingErrorCode.INVALID_RESPONSE)
    return vector

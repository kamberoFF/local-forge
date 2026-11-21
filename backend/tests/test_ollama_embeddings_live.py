import asyncio
import os

import pytest

from document_chunking import MAX_CHUNK_BYTES
from ollama_embeddings import EmbeddingError, OllamaEmbeddings


@pytest.mark.skipif(
    os.getenv("OLLAMA_RUN_EMBEDDING_SMOKE") != "1",
    reason="requires local Ollama with the pinned EmbeddingGemma model",
)
def test_pinned_embedding_model_accepts_chunk_limits_and_rejects_truncation():
    multilingual_limit = "文" * (MAX_CHUNK_BYTES // 3) + "x" * (MAX_CHUNK_BYTES % 3)
    texts = [
        "Quarterly report",
        "Отчет за тримесечието",
        "x" * MAX_CHUNK_BYTES,
        multilingual_limit,
    ]
    assert all(len(text.encode("utf-8")) == MAX_CHUNK_BYTES for text in texts[-2:])

    async def check_model():
        async with OllamaEmbeddings() as client:
            vectors = await client.embed_batch(texts)
            assert [len(vector) for vector in vectors] == [768] * len(texts)
            assert len(set(vectors)) == len(texts)
            await client.verify_model()

            with pytest.raises(
                EmbeddingError, match="^embedding_input_rejected$"
            ) as error:
                await client.embed_batch(["word " * 4096])
            assert not error.value.retryable

    asyncio.run(check_model())

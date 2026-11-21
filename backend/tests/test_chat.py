import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import AsyncExitStack

import httpx
import pytest
from fastapi.testclient import TestClient

from main import app
from ollama_service import OllamaChat, get_ollama_chat


@pytest.fixture
def ollama_upstream() -> Iterator[list[httpx.Response]]:
    responses: list[httpx.Response] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/chat"
        assert json.loads(request.content) == {
            "model": "test-model",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": True,
            "think": False,
        }
        return responses.pop(0)

    async def override() -> AsyncGenerator[OllamaChat]:
        async with AsyncExitStack() as resources:
            client = await resources.enter_async_context(
                httpx.AsyncClient(
                    base_url="http://ollama.test",
                    transport=httpx.MockTransport(respond),
                )
            )
            yield OllamaChat(client, "test-model", resources)

    app.dependency_overrides[get_ollama_chat] = override
    try:
        yield responses
    finally:
        del app.dependency_overrides[get_ollama_chat]


def test_chat_rejects_whitespace_only_prompt():
    with TestClient(app) as client:
        response = client.post("/api/chat", json={"prompt": "  \n"})

    assert response.status_code == 422


def test_chat_streams_text_then_completion(ollama_upstream: list[httpx.Response]):
    ollama_upstream.append(
        httpx.Response(
            200,
            text=(
                '{"done":false,"message":{"content":"","thinking":"internal"}}\n'
                '{"done":false,"message":{"content":"Hi"}}\n'
                '{"done":true,"message":{"content":" there!"}}\n'
            ),
        )
    )

    with TestClient(app) as client:
        response = client.post("/api/chat", json={"prompt": "  Hello  "})

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/x-ndjson"
    assert [json.loads(line) for line in response.iter_lines()] == [
        {"type": "delta", "text": "Hi"},
        {"type": "delta", "text": " there!"},
        {"type": "done"},
    ]


def test_chat_reports_missing_model(ollama_upstream: list[httpx.Response]):
    ollama_upstream.append(httpx.Response(404))

    with TestClient(app) as client:
        response = client.post("/api/chat", json={"prompt": "Hello"})

    assert response.status_code == 502
    assert response.json() == {"detail": "Pull the Ollama model test-model first."}


@pytest.mark.parametrize(
    "tail",
    ['{"error":"internal Ollama details"}\n', "not JSON\n", ""],
)
def test_chat_reports_failures_after_partial_output(
    ollama_upstream: list[httpx.Response], tail: str
):
    ollama_upstream.append(
        httpx.Response(200, text='{"done":false,"message":{"content":"Hi"}}\n' + tail)
    )

    with TestClient(app) as client:
        response = client.post("/api/chat", json={"prompt": "Hello"})

    assert response.status_code == 200
    delta, error = [json.loads(line) for line in response.iter_lines()]
    assert delta == {"type": "delta", "text": "Hi"}
    assert error["type"] == "error"
    assert error["message"]
    assert "internal Ollama details" not in error["message"]

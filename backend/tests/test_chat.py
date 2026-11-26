import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import AsyncExitStack

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.types import Message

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


@pytest.mark.parametrize("first_delta", [False, True])
def test_chat_disconnect_closes_waiting_ollama(ollama_upstream, first_delta):
    async def disconnect() -> None:
        waiting = asyncio.Event()
        closed = asyncio.Event()
        body_received = False
        messages: list[Message] = []

        class WaitingReply(httpx.AsyncByteStream):
            async def __aiter__(self) -> AsyncIterator[bytes]:
                if first_delta:
                    yield b'{"done":false,"message":{"content":"Hi"}}\n'
                waiting.set()
                await asyncio.Future()

            async def aclose(self) -> None:
                await asyncio.sleep(0)
                closed.set()

        async def receive() -> Message:
            nonlocal body_received
            if not body_received:
                body_received = True
                return {"type": "http.request", "body": b'{"prompt":"Hello"}'}
            await waiting.wait()
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            messages.append(message)

        ollama_upstream.append(httpx.Response(200, stream=WaitingReply()))
        async with asyncio.timeout(2):
            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                    "method": "POST",
                    "scheme": "http",
                    "path": "/api/chat",
                    "query_string": b"",
                    "headers": [(b"content-type", b"application/json")],
                },
                receive,
                send,
            )
        assert closed.is_set()
        bodies = [
            event["body"] for event in messages if event["type"] == "http.response.body"
        ]
        assert bodies == ([b'{"type": "delta", "text": "Hi"}\n'] if first_delta else [])

    asyncio.run(disconnect())

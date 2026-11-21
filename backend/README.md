# Local Forge backend

See the [local development guide](../README.md) for installation, service startup, and verification commands.

## Chat API

Send `POST /api/chat` with a JSON body such as `{"prompt":"Say hello."}`. Each request sends one user prompt to the configured model.

The response uses `application/x-ndjson`. Read complete lines and append the text from each `delta` event in order. A `done` event marks success.

```jsonl
{"type":"delta","text":"Hello"}
{"type":"delta","text":"!"}
{"type":"done"}
```

FastAPI returns HTTP 422 for an invalid prompt and HTTP 502 if Ollama fails before the stream starts. A failure after streaming begins ends the stream with `{"type":"error","message":"..."}`. If the connection closes without a terminal event, treat the reply as incomplete.

`GET /health` checks that FastAPI is serving requests.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Base URL for the local Ollama API |
| `OLLAMA_MODEL` | `qwen3:4b` | Installed Ollama model to use for chat |
| `OLLAMA_READ_TIMEOUT` | `120` | Maximum idle read time in seconds, including the wait for the first response |

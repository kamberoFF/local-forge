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

## Asynchronous PDF processing

Send `POST /api/documents` with one PDF in the multipart field `file`.

```powershell
curl.exe --fail-with-body -i -F "file=@report.pdf" http://127.0.0.1:8000/api/documents
```

The API responds with `202 Accepted`, a document summary, and a `Location` header for `GET /api/documents/{document_id}`. The summary contains the ID, filename, byte size, status, attempt count, page count when completed, and error code when failed. Status progresses through `pending`, `processing`, and `completed` or `failed`. A retry returns the document to `pending`. The original PDF is stored in MinIO when the API accepts the upload.

The API reserves the document ID in PostgreSQL before writing to MinIO. If the request is interrupted after the object write, the worker verifies the object and schedules extraction under the same ID. Reservations without a confirmed object remain pending and are checked periodically. Apply `alembic upgrade head` before starting the updated API and worker.

`GET /api/documents/{document_id}/extraction` returns the same extraction shape as the synchronous endpoint. It returns `409` while the result is unavailable. Both read endpoints return `404` for an unknown ID. Uploads return `413` when oversized, `415` when the file does not have a PDF header, and `503` when persistence is unavailable. Structural PDF validation happens in the worker.

The worker retries transient failures up to three total attempts, with 2 and 4 second delays. Interrupted claims expire after the extraction timeout plus 30 seconds. The worker publishes terminal failures to the durable RabbitMQ queue `local-forge.documents.dead`. Each failure includes the document ID, dispatch ID, attempt count, and error code. If broker publication is interrupted, the worker tries that dispatch again when its 30-second reservation expires. Use the dispatch ID to identify duplicate notifications.

Set the PostgreSQL, MinIO, and RabbitMQ credentials in the [root environment file](../.env.example). `POSTGRES_HOST`, `MINIO_HOST`, and `RABBITMQ_HOST` default to `127.0.0.1`. Set `MINIO_SECURE=true` for an HTTPS endpoint or `RABBITMQ_VHOST` for a custom virtual host. Workers connected to one RabbitMQ virtual host must use the same document database and MinIO bucket.

## Synchronous PDF extraction

`POST /api/documents/extract` accepts one PDF in the multipart field `file`.

```powershell
curl.exe --fail-with-body -F "file=@report.pdf" http://127.0.0.1:8000/api/documents/extract
```

The `200` JSON response contains a document UUID, the original filename, the file size in bytes, and PDF metadata. It also returns the extracted text in page order. Page numbers start at 1. Blank and image-only pages have empty text. The UUID identifies the returned extraction. The backend discards the file after the request.

The endpoint returns `413` for oversized uploads and `415` for non-PDF content. It returns `422` for unreadable PDFs, PDFs that require a password, or PDFs that exceed the page or extracted text limits. If extraction is busy or times out, the endpoint returns `503`.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Base URL for the local Ollama API |
| `OLLAMA_MODEL` | `qwen3:4b` | Installed Ollama model to use for chat |
| `OLLAMA_READ_TIMEOUT` | `120` | Maximum idle read time in seconds, including the wait for the first response |
| `DOCUMENTS_LIMITS__MAX_UPLOAD_BYTES` | `10485760` (10 MiB) | Maximum PDF file size in bytes. The request body may include up to 64 KiB of additional multipart data. |
| `DOCUMENTS_LIMITS__MAX_PAGES` | `200` | Maximum number of PDF pages |
| `DOCUMENTS_LIMITS__MAX_OUTPUT_TEXT_BYTES` | `2097152` (2 MiB) | Maximum UTF-8 byte count for extracted text, metadata, and filename combined |
| `DOCUMENTS_EXTRACTION_TIMEOUT_SECONDS` | `20` | Maximum time in seconds to wait for the extraction subprocess |

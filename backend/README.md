# Local Forge backend

FastAPI handles requests and streams replies. Separate workers extract PDF text and publish searchable chunks. PostgreSQL owns job state, MinIO holds the originals, RabbitMQ delivers jobs, and Ollama runs chat and embeddings locally.

## Run and inspect the backend

Start the full app with the [repository launcher](../README.md#run-a-demo). For manual startup, use the [local development guide](../docs/local-development.md#start-the-app) to bring up the services and run the API and workers in separate terminals. The commands below run from `backend/`.

```bash
uv sync --locked
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env fastapi run --host 127.0.0.1 --port 8000
```

With the API running, use [OpenAPI documentation](http://127.0.0.1:8000/docs) to inspect request and response schemas. A `200` from `/health` confirms the HTTP process is serving. A `200` from `/api/documents` also checks the document database path.

| Area | Start here |
| --- | --- |
| Application and HTTP handlers | [FastAPI entry point](main.py), [document requests](ingestion.py), and [chat](chat.py) |
| Upload, state, and delivery | [Document store](document_store.py), [MinIO adapter](document_storage.py), and [RabbitMQ adapter](document_broker.py) |
| Extraction and page preview | [Extraction worker](document_worker.py), [PDF subprocess](pdf_runner.py), and [document previews](document_preview.py) |
| Indexing and retrieval | [Indexing worker](document_index_worker.py), [chunking](document_chunking.py), and [hybrid retrieval](document_retrieval.py) |
| Model requests and cited answers | [Ollama chat](ollama_service.py), [embeddings](ollama_embeddings.py), and [document answers](document_answers.py) |
| Schema and verification | [Alembic migrations](migrations/versions/), [pytest suites](tests/), and [verification scripts](verification/) |

Run the [code checks](../docs/local-development.md#run-the-code-checks) for routine changes. Use [isolated integration services](../docs/local-development.md#run-integration-tests) for tests that exercise database migrations, object storage, or RabbitMQ.

## Chat API

Send `POST /api/chat` with a JSON body such as `{"prompt":"Say hello."}`. For a follow-up, the client can send conversation history with the current prompt. See the [request schema](conversation.py).

The response uses `application/x-ndjson`. Read complete lines and append the text from each `delta` event in order. A `done` event marks success.

```jsonl
{"type":"delta","text":"Hello"}
{"type":"delta","text":"!"}
{"type":"done"}
```

FastAPI returns HTTP 422 for an invalid prompt and HTTP 502 if Ollama fails before the stream starts. A failure after streaming begins ends the stream with `{"type":"error","message":"..."}`. If the connection closes without a terminal event, treat the reply as incomplete.

`GET /health` checks that FastAPI is serving requests.

## Ask PDFs and open sources

Send `POST /api/documents/ask` with a JSON body such as `{"question":"Which parts are covered by the warranty?"}`. Omit `document_ids` to search all indexed PDFs. To scope an answer, send one to 20 distinct IDs for ready PDFs. A selected PDF can become unavailable if someone deletes it or rebuilds its index. Refresh the selection when the API reports `scope_unavailable`.

The response uses `application/x-ndjson`. A `paragraph` event includes text and validated citations. A `done` event reports `answered` or `insufficient_evidence`. Send `X-Answer-Progress: 1` if you want progress events. A stream that closes without a terminal event is incomplete. [Streaming contract tests](tests/test_document_answers.py)

| Endpoint | What it returns |
| --- | --- |
| `GET /api/documents/readiness` | Whether the library is empty, preparing, ready, or needs attention. |
| `GET /api/documents/{id}/pages/{page}/text` | Saved extracted text for a page. Page numbers start at 1. |
| `GET /api/documents/{id}/pages/{page}/preview` | Original page rendered as PNG. Optional paired `start` and `end` offsets request a highlight. |

Use the document ID, page number, and offsets supplied by the citation. The preview reports `X-PDF-Highlight: applied` or `unavailable` for a marked request. The text endpoint lets the UI show the saved evidence independently of the raster. [Preview contract tests](tests/test_page_previews.py)

## Local embeddings

The embedding client uses `embeddinggemma:300m` on a loopback Ollama server. The Compose service disables Ollama cloud features. For a native Ollama server, set `OLLAMA_NO_CLOUD=1` and restart it before using embeddings or cited answers.

For Compose, run `docker compose exec ollama-inference ollama pull embeddinggemma:300m` from the repository root. For a native server, run `ollama pull embeddinggemma:300m`.

From `backend/`, run the live smoke test. It checks the installed digest, 768-dimensional vectors for representative text and 768-byte chunks, and rejection when input exceeds the model context.

```powershell
$env:OLLAMA_RUN_EMBEDDING_SMOKE = "1"
uv run --locked pytest -q tests/test_ollama_embeddings_live.py
Remove-Item Env:OLLAMA_RUN_EMBEDDING_SMOKE
```

Open the client with `async with OllamaEmbeddings() as embeddings` and call `embed_batch` with up to 16 chunk texts. Before publishing a nonempty result, call `verify_model` again. Keep the same model digest for the lifetime of an index.

The worker makes zero Ollama requests for a document with no extracted text. The indexed job records zero chunks and uses the database's existing model and digest. If the database has no model contract, publishing the blank job pins the configured deployment digest in the same transaction.

## Asynchronous PDF processing

Send `POST /api/documents` with one PDF in the multipart field `file`. Read the configured limits from `GET /api/documents/upload-limits`.

```powershell
curl.exe --fail-with-body -i -F "file=@report.pdf" http://127.0.0.1:8000/api/documents
```

The API responds with `202 Accepted`, a document summary, and a `Location` header for `GET /api/documents/{document_id}`. The summary contains the ID, filename, byte size, status, attempt count, page count when completed, and error code when failed. Status progresses through `pending`, `processing`, and `completed` or `failed`. Retrying a failed extraction returns the document to `pending`. The original PDF is stored in MinIO when the API accepts the upload.

The API reserves the document ID in PostgreSQL before writing to MinIO. If the request is interrupted after the object write, the worker verifies the object and schedules extraction under the same ID. Reservations without a confirmed object remain pending and are checked periodically. Apply `alembic upgrade head` before starting the updated API and worker.

For upload recovery, include an optional UUID multipart field named `upload_id`. After a disconnect, read `GET /api/documents/uploads/{upload_id}` for `pending`, `accepted` with a document ID, or `absent`. Resend the same PDF with the original upload ID to recover the reservation. Replays of an accepted upload return the current document summary. A different payload returns `409`. An attempt closed by document deletion returns `410` on replay.

`GET /api/documents/{document_id}/extraction` returns the same extraction shape as the synchronous endpoint. It returns `409` while the result is unavailable. Both read endpoints return `404` for an unknown ID. Uploads return `413` when oversized, `415` when the file does not have a PDF header, and `503` when persistence is unavailable. Structural PDF validation happens in the worker.

The worker retries transient failures up to three total attempts, with 2 and 4 second delays. Interrupted claims expire after the extraction timeout plus 30 seconds. The worker publishes terminal failures to the durable RabbitMQ queue `local-forge.documents.dead`. Each failure includes the document ID, dispatch ID, attempt count, and error code. If broker publication is interrupted, the worker tries that dispatch again when its 30-second reservation expires. Use the dispatch ID to identify duplicate notifications.

Set the PostgreSQL, MinIO, and RabbitMQ credentials in the [root environment file](../.env.example). `POSTGRES_HOST`, `MINIO_HOST`, and `RABBITMQ_HOST` default to `127.0.0.1`. Set `MINIO_SECURE=true` for an HTTPS endpoint or `RABBITMQ_VHOST` for a custom virtual host. Workers connected to one RabbitMQ virtual host must use the same document database and MinIO bucket.

## Document collection and replay

`GET /api/documents` returns confirmed document summaries newest first. Older uploads without a recorded upload time follow dated uploads. The default page size is 25 and the maximum is 100. Pass the returned `next_cursor` as the next request's `cursor`. A null cursor marks the last page.

For failed documents, the status response includes `failure_token` and `failure_notification_confirmed`. Once the notification is confirmed, send the token in a JSON body to `POST /api/documents/{document_id}/replay`. A successful replay returns `202` and the existing status URL in `Location`. Continue polling that URL. A `409` means the failure is currently ineligible or its token is stale. Check the document's current status before retrying.

## Check indexing status and retry failures

From `backend/`, set `$documentId` to the document UUID and run the status command with your PostgreSQL environment settings.

```powershell
uv run --locked --env-file ../.env python -m document_index status $documentId
```

The JSON response includes `document_id`, `status`, `attempts`, and `chunk_count`. A job can be `pending`, `processing`, `indexed`, or `failed`. The chunk count is `null` before publication and `0` for an indexed document with no text.

For a failed job, the response also includes `error_code` and `failure_token`. Set `$failureToken` to that token to schedule a fresh attempt.

```powershell
uv run --locked --env-file ../.env python -m document_index retry $documentId --failure-token $failureToken
```

A successful retry returns a `pending` summary with zero attempts. You can schedule a retry during a RabbitMQ outage. The worker dispatches the pending job when it reconnects. Both commands exit nonzero and report errors on standard error. If a retry is rejected, run `status` again to see the current state and token.

## Rebuild an older document index

From `backend/`, run the rebuild command with the document UUID and your PostgreSQL environment settings.

```powershell
uv run --locked --env-file ../.env python -m document_index rebuild $documentId
```

The command removes that document's indexed chunks and schedules one indexing job in the same transaction. Search excludes the document until the worker publishes the replacement chunks from the saved extraction. The original PDF, extraction, and existing page range links remain available throughout.

You can schedule a rebuild while RabbitMQ is offline. Repeating the command returns the current job when indexing is in progress or its revision is already current or newer. If indexing fails, use the current failure token with `retry`.

## Delete a document

`DELETE /api/documents/{document_id}` returns `202 Accepted` once the confirmed upload and its processed data have been removed and original cleanup is queued. Poll the URL in `Location`. It returns `200` with `{"status":"pending"}` while the original is still awaiting cleanup, `204` after cleanup, or `409` if the document still exists. An upload reservation awaiting confirmation cannot be deleted. Repeating a delete returns the same `202` while cleanup is pending and `204` once it is complete.

The extraction worker checks for cleanup independently of RabbitMQ. It polls once per second when idle and reserves each task for up to 30 seconds before contacting MinIO. MinIO failures retry after 2, 4, 8, 16, and 32 seconds, then every 60 seconds until completion. If the worker is interrupted, another worker can try again after the lease expires. An absent original or bucket completes cleanup.

## Stored originals audit

From `backend/`, use the existing PostgreSQL and MinIO environment settings to run the audit.

```powershell
uv run --locked --env-file ../.env python -m audit_originals
```

The audit lists one canonical PDF key per line when the object has no matching document row or pending cleanup. Pending upload reservations protect their originals. An empty or absent bucket produces no output. The audit leaves objects and document rows intact. On an incomplete scan, it exits nonzero and reports the failure on standard error. Treat any keys printed during that run as partial results.

## Synchronous PDF extraction

`POST /api/documents/extract` accepts one PDF in the multipart field `file`.

```powershell
curl.exe --fail-with-body -F "file=@report.pdf" http://127.0.0.1:8000/api/documents/extract
```

The `200` JSON response contains a document UUID, the original filename, the file size in bytes, and PDF metadata. It also returns the extracted text in page order. Page numbers start at 1. Blank and image-only pages have empty text. The UUID identifies the returned extraction. The backend discards the file after the request.

The endpoint returns `413` for oversized uploads and `415` for non-PDF content. It returns `422` for unreadable PDFs, PDFs that require a password, or PDFs that exceed the page or extracted text limits. If extraction is busy or times out, the endpoint returns `503`.

## Environment variables

The [repository template](../.env.example) lists the values needed for a local stack. The table shows application defaults when a setting is absent. New `.env` files from the template set both Ollama timeouts to 240 seconds for CPU inference. [Service connection settings](document_settings.py) · [Ports and Compose project names](../docs/local-development.md#choose-a-local-configuration)

| Variable | Default | Purpose |
| --- | --- | --- |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Base URL for the local Ollama API. Cited answers require a loopback origin. |
| `OLLAMA_MODEL` | `qwen3:4b` | Installed Ollama model to use for chat |
| `OLLAMA_READ_TIMEOUT` | `120` | Maximum idle read time in seconds, including the wait for the first response |
| `OLLAMA_GENERATION_TIMEOUT` | `120` | Total time in seconds to open and read the Ollama stream for a cited answer |
| `OLLAMA_EMBEDDING_BASE_URL` | `http://127.0.0.1:11434` | Loopback origin for the embedding API |
| `OLLAMA_EMBEDDING_EXPECTED_DIGEST` | Pinned EmbeddingGemma manifest digest | Expected digest reported by `GET /api/tags` |
| `OLLAMA_EMBEDDING_REQUEST_TIMEOUT` | `60` | Deadline for each Ollama embedding or digest request, in seconds |
| `DOCUMENTS_LIMITS__MAX_UPLOAD_BYTES` | `10485760` (10 MiB) | Maximum PDF file size in bytes. The request body may include up to 64 KiB of additional multipart data. |
| `DOCUMENTS_LIMITS__MAX_PAGES` | `200` | Maximum number of PDF pages |
| `DOCUMENTS_LIMITS__MAX_OUTPUT_TEXT_BYTES` | `2097152` (2 MiB) | Maximum UTF-8 byte count for extracted text, metadata, and filename combined |
| `DOCUMENTS_EXTRACTION_TIMEOUT_SECONDS` | `20` | Maximum time in seconds to wait for the extraction subprocess |

# Local development and operations

Start with the [launcher quickstart](../README.md#run-a-demo) for the full application. Use this guide to run individual processes, isolate integration tests, and enable local metrics.

## Choose a local configuration

The frontend, API, and Compose ports bind to loopback in the documented setup. The launcher defaults to the Compose project `local-forge`. Use the same `LOCAL_FORGE_PROJECT` for launcher commands that act on a different checkout's containers. When invoking Compose directly, pass the matching name with `-p NAME`.

| Component | Default host port | Configuration |
| --- | --- | --- |
| Frontend | 3000 | Launcher flag `--ui-port` |
| FastAPI | 8000 | Launcher flag `--api-port` |
| PostgreSQL with pgvector | 5433 | `POSTGRES_PORT` |
| Ollama | 11434 | `OLLAMA_PORT`. For a custom endpoint, also set both Ollama base URLs. |
| MinIO | 9000 | `MINIO_PORT` |
| RabbitMQ | 5672 | `RABBITMQ_PORT` |
| RabbitMQ management UI | 15672 | `RABBITMQ_MANAGEMENT_PORT` |
| Prometheus | 9090 | `PROMETHEUS_PORT` when you enable the metrics overlay |

Put the infrastructure settings in the repository's `.env`. Keep that file with the Compose volumes it initialized. The launcher reuses existing containers. Choose a new project name and free ports for an isolated setup. See the [environment template](../.env.example) and [backend settings](../backend/README.md#environment-variables).

## Start local development

Use Windows PowerShell from the repository root, the folder containing `compose.yaml`. The manual commands below are useful when you want to run the API or workers in separate terminals.

### First start

1. Install Docker Desktop, uv, and Bun. uv uses the Python version in `backend/.python-version`.
2. Create `.env` if needed, then open it.

   ```powershell
   if (-not (Test-Path .env)) { Copy-Item .env.example .env }
   notepad .env
   ```

   Fill in any blank `POSTGRES_PASSWORD`, `MINIO_PASSWORD`, and `RABBITMQ_PASSWORD` values, then save the file. Use at least eight characters for `MINIO_PASSWORD`.

3. Install the frontend dependencies.

   ```powershell
   Push-Location frontend
   bun install --frozen-lockfile
   Pop-Location
   ```

4. Continue with [Start the app](#start-the-app). uv installs the backend dependencies when you run the migration.

### Start the app

Follow these steps on the first start and on subsequent starts.

Prometheus and document metrics are off by default. To collect metrics on this run, follow [Enable local document metrics](#enable-local-document-metrics) before starting the API and extraction worker in step 3.

1. Open Docker Desktop and wait for its engine to start. Start the containers from the repository root and wait for Compose to finish. The first start can take a few minutes while Docker builds MinIO and downloads images.

   ```powershell
   docker compose -f compose.yaml -f compose.ingestion.yaml up -d --wait
   ```

   On the first start, download both models into the Ollama container. Docker keeps the models between starts.

   ```powershell
   docker compose exec -T ollama-inference ollama pull qwen3:4b
   docker compose exec -T ollama-inference ollama pull embeddinggemma:300m
   ```

2. Apply the database migrations before starting the API and workers. This command also works when the database is already up to date.

   ```powershell
   Push-Location backend
   uv run --locked --env-file ../.env alembic upgrade head
   Pop-Location
   ```

3. Run each block in its own PowerShell tab. Start each tab in the repository root and leave all four tabs open while you use the app.

   **API**

   ```powershell
   Set-Location backend
   uv run --locked --env-file ../.env fastapi run --host 127.0.0.1 --port 8000
   ```

   **PDF extraction worker**

   ```powershell
   Set-Location backend
   uv run --locked --env-file ../.env python -m document_worker
   ```

   **Document indexing worker**

   ```powershell
   Set-Location backend
   uv run --locked --env-file ../.env python -m document_index_worker
   ```

   **Frontend**

   ```powershell
   Set-Location frontend
   bun run dev --host 127.0.0.1 --port 3000 --strictPort
   ```

4. Open [Local Forge](http://127.0.0.1:3000). Open the [document API](http://127.0.0.1:3000/api/documents) to check that the frontend can reach the database through FastAPI. If you see `Document services are unavailable.`, check that Compose finished and that you started the API with `--env-file ../.env`. If a job stays pending, check the matching worker tab for errors.

Ollama runs on the CPU in this setup. The first reply can take longer while the model loads.

### Enable local document metrics

1. Open `.env` in the repository root and add these settings. If you copied `.env.example`, uncomment the existing lines.

   ```dotenv
   LOCAL_FORGE_OTLP_METRICS_ENDPOINT=http://127.0.0.1:9090/api/v1/otlp/v1/metrics
   LOCAL_FORGE_BACKLOG_OBSERVER_ENABLED=true
   ```

   The endpoint enables upload and extraction metrics. The second setting also enables [extraction backlog metrics](#extraction-backlog) in the API. If you set `PROMETHEUS_PORT` in `.env`, replace `9090` with that port in the endpoint and UI address.

2. With Docker running, start Prometheus from the repository root. If you named the launcher project with `LOCAL_FORGE_PROJECT`, pass that same project name to Compose with `-p NAME`.

   ```powershell
   docker compose -f compose.yaml -f compose.ingestion.yaml -f compose.metrics.yaml up -d --wait prometheus
   ```

3. If the API and extraction worker are already running, press `Ctrl+C` in those two tabs. Start them with the commands in [step 3 of Start the app](#start-the-app) so they read the updated `.env`. If you use the launcher, stop and restart the launcher instead.
4. Upload a PDF and wait for extraction to finish. After the next export, open the [Prometheus query UI](http://127.0.0.1:9090/query) and run `local_forge_extraction_duration_seconds_count`. See [Query local document metrics](#query-local-document-metrics) for the other series.

### Stop the app

Press `Ctrl+C` in the four app tabs. Then stop the containers from the repository root. Docker keeps your documents, database, and downloaded models.

```powershell
docker compose -f compose.yaml -f compose.ingestion.yaml stop
```

If you enabled metrics, include `-f compose.metrics.yaml` before `stop` to stop Prometheus too. Docker keeps its metrics data in a named volume.

## Run PDF processing

Set `POSTGRES_PASSWORD`, `MINIO_PASSWORD` (at least eight characters), and `RABBITMQ_PASSWORD` in the root `.env`. See [the environment template](../.env.example). From the repository root, start just the ingestion services.

```powershell
docker compose -f compose.yaml -f compose.ingestion.yaml up -d --wait postgres-pgvector minio rabbitmq
```

The first start builds the pinned MinIO Community Edition source release. The development services bind to loopback and use named volumes. Ollama is optional for PDF processing. [MinIO release](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z)

When upgrading from an older release, stop the extraction worker before applying the migration. The migration enables pgvector on existing development volumes and schedules every completed extraction. Start the updated worker afterward so new completions schedule indexing in the same transaction.

From `backend/`, apply the schema and start the API.

```powershell
uv sync --locked
uv run --locked --env-file ../.env alembic upgrade head
uv run --locked --env-file ../.env fastapi dev
```

From `backend/` in a separate terminal, start the worker.

```powershell
uv run --locked --env-file ../.env python -m document_worker
```

Start the frontend and upload a PDF on the home route. Keep the resulting URL to revisit that document's status. See the [frontend guide](../frontend/README.md#run-the-frontend) for proxy configuration and static preview.

## Run integration tests

Use a dedicated Compose project with its own volumes and ports. From the repository root, create an ignored `integration.env` from `.env.example` and set independent passwords and host ports. Keep development workers connected to the development stack.

```powershell
docker compose -p local-forge-integration --env-file integration.env -f compose.yaml -f compose.ingestion.yaml up -d --wait postgres-pgvector minio rabbitmq
```

From `backend/`, apply the migration and run the integration test. The test starts its own Python worker.

```powershell
uv run --locked --env-file ../integration.env alembic upgrade head
$env:DOCUMENTS_RUN_INTEGRATION = '1'
uv run --locked --env-file ../integration.env pytest tests/test_ingestion_integration.py
Remove-Item Env:DOCUMENTS_RUN_INTEGRATION
```

The PostgreSQL migration tests use temporary databases and need a test role that can create databases and enable pgvector.

```powershell
$env:DOCUMENTS_RUN_INDEX_SCHEMA_INTEGRATION = '1'
uv run --locked --env-file ../integration.env pytest tests/test_document_index_schema_integration.py
Remove-Item Env:DOCUMENTS_RUN_INDEX_SCHEMA_INTEGRATION
```

The indexing worker tests use the same isolated PostgreSQL and RabbitMQ services and a test embedding endpoint. Stop any other indexing workers connected to the test virtual host before running them.

```powershell
$env:DOCUMENTS_RUN_INDEX_WORKER_INTEGRATION = '1'
uv run --locked --env-file ../integration.env pytest tests/test_document_index_worker_integration.py
Remove-Item Env:DOCUMENTS_RUN_INDEX_WORKER_INTEGRATION
```

## Query local document metrics

Each process exports cumulative observations every five seconds by default. Set `LOCAL_FORGE_METRICS_EXPORT_INTERVAL_SECONDS` to change the interval. Each export has a two-second timeout and runs in the background. Prometheus can go offline while the API and worker continue processing documents.

Open `http://127.0.0.1:9090/query` and query the series below. The `job` label identifies the API or worker, and `instance` identifies one process startup.

| Series | Labels |
| --- | --- |
| `local_forge_upload_handler_duration_seconds_count` | `outcome` is `accepted`, `rejected`, or `unavailable`. |
| `local_forge_extraction_duration_seconds_count` | `outcome` is `completed` or `failed`. |
| `local_forge_extraction_retries_total` | `kind` is `automatic` or `replay`. |
| `local_forge_extraction_backlog` | `state` is `awaiting_upload_confirmation`, `pending_extraction`, `claimed_extraction`, or `awaiting_failure_notification`. |
| `local_forge_extraction_backlog_last_success_timestamp_seconds` | Unix time of the last successful snapshot. |

### Extraction backlog

Set `LOCAL_FORGE_BACKLOG_OBSERVER_ENABLED=true` for exactly one API process per database. If you run multiple API processes, give the designated observer its own environment and leave the setting false for the other processes. Use one server worker for the designated observer because all workers under the same server inherit its environment.

The observer samples immediately and waits ten seconds after each attempt by default. Set `LOCAL_FORGE_BACKLOG_SAMPLE_INTERVAL_SECONDS` to change that interval. Each sample uses a separate PostgreSQL connection and a read-only statement outside request handling, with a two-second connection deadline and a two-second statement deadline.

Run this query to show the latest observer's four counts while its last successful snapshot is less than 20 seconds old. If you change the sample interval, replace `20` with twice the configured interval in seconds.

```promql
local_forge_extraction_backlog{job="local-forge-api"}
and on (job, instance)
(
  topk(1, local_forge_extraction_backlog_last_success_timestamp_seconds{job="local-forge-api"})
  > (time() - 20)
)
```

A successful empty sample returns four zeroes. The query returns no series before the first successful sample or once the snapshot expires. During a database outage the timestamp retains the last successful value. After PostgreSQL recovers, the next successful sample advances the timestamp and restores the counts.

## Run document indexing

Start the PDF processing services, apply the migration, and start the extraction worker. From the repository root, start Ollama and pull the embedding model.

```powershell
docker compose up -d --wait ollama-inference
docker compose exec ollama-inference ollama pull embeddinggemma:300m
```

The Compose service disables Ollama cloud features. For GPU inference on Windows, use [native Ollama](https://docs.ollama.com/windows) and start Compose without `ollama-inference`. Set `OLLAMA_NO_CLOUD=1` before starting native Ollama, then run `ollama pull qwen3:4b` and `ollama pull embeddinggemma:300m` on the host. If Ollama uses a custom port, set `OLLAMA_BASE_URL` and `OLLAMA_EMBEDDING_BASE_URL` in `.env` to its loopback origin. Use the same pinned model digest for every indexing worker connected to the database. See [local embedding settings](../backend/README.md#environment-variables).

From `backend/` in another terminal, start the indexing worker.

```powershell
uv run --locked --env-file ../.env python -m document_index_worker
```

The worker uses PostgreSQL for job state and the durable RabbitMQ queue `local-forge.documents.index` for delivery. Point all indexing workers on a RabbitMQ virtual host at the same PostgreSQL database. The worker processes one document at a time and logs document IDs, dispatch IDs, and failure codes.

## Verify the services

From the repository root, check pgvector and the model.

```powershell
docker compose exec -T postgres-pgvector sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh "SELECT '[1,2,3]'::vector;"
docker compose exec ollama-inference ollama list
```

The query prints `[1,2,3]`. The root `compose.yaml` mounts `docker/postgres/initdb/001-enable-pgvector.sql`, which PostgreSQL runs on a fresh volume. The indexing migration enables it on an existing development volume.

With FastAPI running, check its health and send a chat prompt. The response prints `delta` events as text arrives and ends with a `done` event.

```powershell
curl.exe --fail http://127.0.0.1:8000/health
'{"prompt":"Say hello in one short sentence."}' |
  curl.exe --fail-with-body --no-buffer -H "Content-Type: application/json" --data-binary '@-' http://127.0.0.1:8000/api/chat
```

Cold starts can take longer while Ollama loads the model. When you finish, follow [Stop the app](#stop-the-app).

## Run the code checks

From `backend/`:

```powershell
uv run --locked pytest
uv run --locked ruff check . ../scripts
uv run --locked ruff format --check . ../scripts
uv run --locked alembic heads
```

From `frontend/`:

```powershell
bun run lint
bun run typecheck
bun run test --run
bun run build
```

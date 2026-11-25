# Page-aware indexing verification

The opt-in suite uploads generated PDFs through the FastAPI routes and runs both workers as separate processes. It uses real PostgreSQL, MinIO, RabbitMQ, and Ollama. Each test creates and removes its own database and MinIO bucket. The test role needs permission to create databases and enable the pgvector extension.

## Start an isolated stack

On Windows with Docker Desktop, copy `.env.example` to `integration.env`. Set independent passwords, unused loopback ports, `RABBITMQ_VHOST=index-verify`, and `OLLAMA_EMBEDDING_BASE_URL` for your dedicated Ollama server. Keep other workers off this virtual host. This suite stops and restarts RabbitMQ and Ollama during the outage check.

From the repository root, start the dedicated services and configure PostgreSQL to record commit times.

```powershell
$verifyCompose = @('-p', 'local-forge-index-verify', '--env-file', 'integration.env', '-f', 'compose.yaml', '-f', 'compose.ingestion.yaml')
docker compose @verifyCompose up -d --wait postgres-pgvector minio rabbitmq
docker compose @verifyCompose exec -T postgres-pgvector sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "ALTER SYSTEM SET track_commit_timestamp = on"'
docker compose @verifyCompose restart postgres-pgvector
docker compose @verifyCompose up -d --wait postgres-pgvector
docker compose @verifyCompose exec -T rabbitmq sh -c 'rabbitmqctl add_vhost index-verify && rabbitmqctl set_permissions -p index-verify "$RABBITMQ_DEFAULT_USER" ".*" ".*" ".*"'
```

Run a dedicated local Ollama server with `OLLAMA_NO_CLOUD=1` and install `embeddinggemma:300m`. For the rebuild Ask checks, install the configured chat model and set `OLLAMA_BASE_URL` to the same server. For a GPU baseline, run [Ollama on Windows](https://docs.ollama.com/windows) with your GPU enabled. For the functional checks, you can also run `docker compose @verifyCompose up -d --wait ollama-inference` and pull the model with `docker compose @verifyCompose exec ollama-inference ollama pull embeddinggemma:300m`.

For the outage test, provide a PowerShell script that accepts `stop` and `start` and controls only this Ollama instance. If it runs in a container, set `$env:INDEX_VERIFICATION_OLLAMA_CONTAINER = docker compose @verifyCompose ps -q ollama-inference` and use the script below. For a native server, use your launcher and the PID of the dedicated server.

```powershell
param([ValidateSet('start', 'stop')][string]$Action)
docker $Action $env:INDEX_VERIFICATION_OLLAMA_CONTAINER
exit $LASTEXITCODE
```

Create a detached checkout of the pre-indexing worker, then point pytest at that checkout and the service controls. The suite starts and stops both workers itself and runs Alembic at the required revisions.

```powershell
$legacy = Join-Path $env:TEMP 'local-forge-pre-indexing'
git worktree add --detach $legacy 6dcc2e0
$env:INDEX_VERIFICATION_LEGACY_BACKEND = Join-Path $legacy 'backend'
$revisionOne = Join-Path $env:TEMP 'local-forge-chunking-revision-one'
git worktree add --detach $revisionOne e768343
$env:INDEX_VERIFICATION_REVISION_ONE_BACKEND = Join-Path $revisionOne 'backend'
$env:INDEX_VERIFICATION_RABBITMQ_CONTAINER = docker compose @verifyCompose ps -q rabbitmq
$env:INDEX_VERIFICATION_OLLAMA_CONTROL = 'C:\path\to\control-test-ollama.ps1'
$env:DOCUMENTS_RUN_INDEX_END_TO_END = '1'
$env:OLLAMA_RUN_EMBEDDING_SMOKE = '1'
Set-Location backend
uv run --locked --env-file ../integration.env pytest -q -W error::DeprecationWarning tests/test_ollama_embeddings_live.py
uv run --locked --env-file ../integration.env pytest -q -s -W error::DeprecationWarning tests/test_indexing_end_to_end.py
```

Use `-k baseline` to run the six timing trials alone, or `-k 'not baseline'` to run only the functional checks. The timing trials print one JSON record per successful sample. The pytest summary reports failed samples, and each record includes its attempt count.

## Verify per-document rebuild and deletion

With the same isolated services and environment, run the focused rebuild checks from `backend/`.

```powershell
$env:DOCUMENTS_RUN_INDEX_CLI_INTEGRATION = '1'
uv run --locked --env-file ../integration.env pytest -q -W error::DeprecationWarning tests/test_document_index_cli_integration.py
uv run --locked --env-file ../integration.env pytest -q -W error::DeprecationWarning tests/test_indexing_end_to_end.py -k rebuild
```

The tests index generated PDFs with the revision 1 worker, then rebuild them with the current worker. The rebuild Ask check captures a revision 1 citation, stops RabbitMQ, and submits two rebuild requests. It follows the saved range while the document is absent from Ask, and asks for a fact from the second PDF. A worker with a mismatched model digest creates a terminal failure through real Ollama model verification. The test retries with the current failure token and follows the original page range after the replacement index publishes.

The interruption check blocks PostgreSQL after the first replacement insert, kills the worker, and waits for its lease to expire. A new worker publishes a complete replacement set on the next attempt. The deletion checks observe PostgreSQL lock waits to prove overlap. They cover rebuild before deletion, deletion before rebuild, and replacement publication before deletion. After late RabbitMQ deliveries, each check reads the document, extraction, and page endpoints and verifies the deleted index is absent.

On 2026-11-25, the five focused cases and all 20 PostgreSQL CLI cases passed against the isolated services. The Ask fixture replaced four revision 1 chunks with five revision 2 chunks. The old highlighted preview and original PDF matched their earlier bytes both during and after the rebuild. All three deletion races left zero chunks for the deleted document. Read-only counts after the run returned 10,000 and 10,005 chunks for the two preserved retrieval corpora.

## What the baseline measures

The fixtures use PyMuPDF's bundled Unicode font and 24 rows of English, Cyrillic, and CJK text per nonblank page. Page 2 is blank in the 25- and 200-page PDFs. Each sample uses a newly uploaded document and a fresh indexing worker. Cold samples unload the model and confirm it is absent from `/api/ps`. Warm samples run an untimed embedding and confirm the pinned model is resident. The container services stay running and the operating system and GPU shader caches retain their existing state. [Ollama running models API](https://docs.ollama.com/api/ps)

Elapsed time is the difference between PostgreSQL's commit timestamps for the completed document and its indexed job. It covers dispatch, model work, and publication. The suite confirms all expected chunk rows share the indexing job's publication transaction and verifies their offsets against the extraction response. The Windows process peak working set includes Python startup and indexing through publication. [PostgreSQL commit timestamp functions](https://www.postgresql.org/docs/17/functions-info.html#FUNCTIONS-COMMIT-TIMESTAMP) · [Windows peak working set](https://learn.microsoft.com/en-us/dotnet/api/system.diagnostics.process.peakworkingset64)

## Recorded environment

- Windows 11 Pro N build `26300`, AMD Ryzen 7 7735HS with 8 cores and 16 logical processors, 16 GB RAM, and NVIDIA GeForce RTX 4050 Laptop GPU with 6 GB VRAM and driver `616.92`. Three CPU samples before the baseline ranged from 3.6% to 4.0%. Trials alternated cold and warm for each size.
- Docker Desktop `4.99.0`, Engine `29.9.3`, and a Linux VM with 16 logical CPUs and 7.36 GiB memory. PostgreSQL `17.12`, pgvector `0.8.7`, RabbitMQ `4.2.9`, and MinIO `RELEASE.2025-10-15T17-29-55Z`.
- Native Python `3.14.6` and PyMuPDF `2.1`. One document per indexing worker, with batches of at most 16 chunks, 60-second per-request deadlines, and default extraction limits.
- Native Ollama `0.40.16` with cloud features disabled. `embeddinggemma:300m` used manifest digest `85462619ee721b466c5927d109d4cb765861907d5417b9109caebc4e614679f1` and 768 dimensions. The runner logged 25 of 25 layers on the RTX 4050 via Vulkan, and `/api/ps` reported 676,205,690 bytes for both model size and VRAM size in each trial.

## Local baseline on 2026-11-21

One cold and one warm trial ran at each size. All six committed the expected chunk set on the first attempt. These samples record the baseline on this host.

| Pages | Model | Extraction commit (UTC) | Chunks | Elapsed (s) | Chunks/s | Worker peak (bytes) | Attempts |
| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |
| 1 | cold | 14:04:50.951522 | 3 | 3.180183 | 0.943 | 111,861,760 | 1 |
| 1 | warm | 14:04:58.576620 | 3 | 0.709443 | 4.229 | 103,796,736 | 1 |
| 25 | cold | 14:05:04.494792 | 72 | 4.101342 | 17.555 | 107,335,680 | 1 |
| 25 | warm | 14:05:13.925249 | 72 | 1.486171 | 48.447 | 107,536,384 | 1 |
| 200 | cold | 14:05:28.810812 | 597 | 14.408315 | 41.434 | 128,860,160 | 1 |
| 200 | warm | 14:05:56.652653 | 597 | 12.311379 | 48.492 | 129,286,144 | 1 |

| Pages | PDF bytes | Extracted UTF-8 bytes | Fixture SHA-256 |
| ---: | ---: | ---: | --- |
| 1 | 17,332 | 2,268 | `d15f636a6717fd00a22070f31289a7ba1b474200a4b0c755b281f33a091b095f` |
| 25 | 169,248 | 54,110 | `8ba6cfbcacbba75aa90930151e952e5deb28686c71834073db982b5609839682` |
| 200 | 1,335,107 | 448,560 | `ee8789d2c2921c4752f15bb379a4126f6dfbccac2e7de29696b0761c7ac108b7` |

The real-model smoke test and all nine upload, recovery, and baseline cases passed. The smoke test and all six timing trials passed again with the updated lease checks. The failure-injection cases exhausted three attempts during the Ollama outage, completed one operator retry after RabbitMQ restarted, and recovered one interrupted worker claim on its second attempt. An earlier outage check stalled in the Windows service launcher while waiting for inherited output pipes. The full rerun used temporary files for control command output and completed successfully.

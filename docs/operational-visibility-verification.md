# Verify operational visibility

Use a disposable Compose project with empty volumes, dedicated host ports, and its own environment file. Copy the environment template to `operational.env` and set unique passwords for PostgreSQL, MinIO, and RabbitMQ. Choose free host ports. The commands use API port `18093` and Prometheus port `29092`. [Environment template](../.env.example)

## Start the operator stack

Add these settings to `operational.env` for the outage checks.

```
PROMETHEUS_PORT=29092
LOCAL_FORGE_OTLP_METRICS_ENDPOINT=http://127.0.0.1:29092/api/v1/otlp/v1/metrics
LOCAL_FORGE_METRICS_EXPORT_INTERVAL_SECONDS=1
LOCAL_FORGE_BACKLOG_OBSERVER_ENABLED=true
LOCAL_FORGE_BACKLOG_SAMPLE_INTERVAL_SECONDS=3
```

Run these commands from the repository root. Keep the Compose arguments for the outage checks.

```powershell
$stack = @('-p', 'local-forge-operational', '--env-file', 'operational.env',
    '-f', 'compose.yaml', '-f', 'compose.ingestion.yaml', '-f', 'compose.metrics.yaml')
docker compose @stack up -d --wait postgres-pgvector minio rabbitmq prometheus
Set-Location backend
uv run --locked --env-file ../operational.env alembic upgrade head
```

From `backend`, start each process in its own terminal. Run one API process so it is the sole observer.

```powershell
uv run --locked --env-file ../operational.env python -m uvicorn main:app --port 18093 --no-access-log 2>&1 | Tee-Object api.log
```

```powershell
uv run --locked --env-file ../operational.env python -m document_worker 2>&1 | Tee-Object worker.log
```

## Trace a failed document

From `backend`, upload a file with a valid PDF header and an invalid body. Repeat the status request until it returns `failed` and `failure_notification_confirmed` is true.

```powershell
Set-Content -LiteralPath invalid.pdf -Value '%PDF-1.7', 'OPS_BODY_SENTINEL' -Encoding ascii
$api = 'http://127.0.0.1:18093'
$upload = curl.exe --fail-with-body -sS -F 'file=@invalid.pdf;filename=OPS_FILENAME_SENTINEL.pdf' "$api/api/documents" | ConvertFrom-Json
$id = $upload.document_id
$status = Invoke-RestMethod "$api/api/documents/$id"
$status | Select-Object document_id,status,attempts,error_code,failure_token,failure_notification_confirmed
Select-String -LiteralPath api.log,worker.log -SimpleMatch ('"document_id":"' + $id + '"') |
    ForEach-Object { $_.Line.Substring($_.Line.IndexOf('{')) | ConvertFrom-Json } |
    Select-Object timestamp,service,event,dispatch_id,next_dispatch_id,attempt,error_code,outcome
```

Match the dispatch ID across `upload_reserved`, `upload_confirmed`, `extraction_claimed`, and `extraction_finished`. Match `extraction_finished.next_dispatch_id` and the status response's `failure_token` to `failure_notification_confirmed.dispatch_id`. Verify the UTC timestamps, attempt 1, and error code `invalid`. Use dispatch IDs to follow transitions if the processes write records out of order.

### Recorded failure

The upload returned document ID `93aed13d-bd91-4ab8-8615-269c9a75f4ae`. The status response returned `status=failed`, `attempts=1`, `error_code=invalid`, and `failure_notification_confirmed=true`. Its `failure_token` was `4fbf0261-15d5-425c-aef1-0869fb8a82a9`.

| Time on 2026-11-23 (UTC) | Service | Event | Dispatch ID |
| --- | --- | --- | --- |
| 09:12:25.890076 | `api` | `upload_reserved` | `c4d389e6-3528-4e01-a78e-02b2b3e46c6e` |
| 09:12:25.913864 | `api` | `upload_confirmed` | `c4d389e6-3528-4e01-a78e-02b2b3e46c6e` |
| 09:12:26.420745 | `extraction_worker` | `extraction_claimed` | `c4d389e6-3528-4e01-a78e-02b2b3e46c6e` |
| 09:12:26.842159 | `extraction_worker` | `extraction_finished` | `c4d389e6-3528-4e01-a78e-02b2b3e46c6e` |
| 09:12:26.864719 | `extraction_worker` | `failure_notification_confirmed` | `4fbf0261-15d5-425c-aef1-0869fb8a82a9` |

All five records contain the returned document ID. The claim, finish, and notification show attempt 1. The finish records `failed`, `invalid`, and the confirmed notification's dispatch ID as `next_dispatch_id`.

## Exercise recovery and duplicate delivery

Prepare a separate Compose project with its own database, empty volumes, and dedicated host ports. Copy the environment template to `operational-tests.env`, set credentials and ports for this project, leave `LOCAL_FORGE_OTLP_METRICS_ENDPOINT` unset, and set `LOCAL_FORGE_BACKLOG_OBSERVER_ENABLED=false`. This keeps test activity out of the operator's Prometheus data. The tests start their own extraction worker.

From the repository root, start the test services and upgrade the schema.

```powershell
$tests = @('-p', 'local-forge-operational-tests', '--env-file', 'operational-tests.env',
    '-f', 'compose.yaml', '-f', 'compose.ingestion.yaml')
docker compose @tests up -d --wait postgres-pgvector minio rabbitmq
Set-Location backend
uv run --locked --env-file ../operational-tests.env alembic upgrade head
```

From `backend`, run the targeted tests in a shell with no `LOCAL_FORGE_OTLP_METRICS_ENDPOINT` override.

```powershell
$env:DOCUMENTS_RUN_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_SCHEMA_INTEGRATION = '1'
uv run --locked --env-file ../operational-tests.env pytest -q tests/test_ingestion_integration.py tests/test_document_index_schema_integration.py tests/test_document_metrics.py tests/test_document_worker.py tests/test_document_backlog.py
```

The ingestion tests interrupt an upload after MinIO stores its original. Recovery completes extraction under the reserved ID and preserves the request timestamp. The tests expire a claim, verify that its owner cannot publish, and match the retry's next dispatch ID to the new claim. They verify that duplicate and stale deliveries leave the attempt count and transition records unchanged. A malformed delivery emits a fixed diagnostic. The captured logs omit the broker body, an injected storage exception, the PDF filename, page text, and metadata. [Ingestion tests](../backend/tests/test_ingestion_integration.py)

The migration test upgrades from `0004_document_index`, preserves saved status and extraction, and dates a new extraction request when an older failure is replayed. The metrics tests check the labels, cumulative exports, and counts for terminal outcomes and scheduled retries. [Migration tests](../backend/tests/test_document_index_schema_integration.py) · [Metrics tests](../backend/tests/test_document_metrics.py)

The PostgreSQL metric test completes an undated request restored from the old schema and verifies that it contributes no duration. It then confirms a new reservation, retries an expired lease, and completes through a fresh store instance. The worker records one automatic retry and one duration from the persisted request timestamp, even after stale and duplicate deliveries. [PostgreSQL metric test](../backend/tests/test_document_index_schema_integration.py)

## Exercise the outages separately

Use your operator stack. Record the Prometheus histogram counts and retry counters before and after each case. Sum the series for each `outcome` or `kind` across process instances. Use a six-second cutoff in the backlog freshness query for the three-second sample interval. [Metric names and backlog query](local-development.md#query-local-document-metrics)

1. Wait for Prometheus to show the initial failure, then stop the extraction worker. Replay the invalid PDF using its confirmed `failure_token`. Expect HTTP `202` and the same document ID. Start the worker again and wait for the next failure. Check that the replay counter and failed histogram count each increase by one and that the worker has a new `instance` label. Match the old notification dispatch to the replay, and the replay's new dispatch to the next claim.
2. From the repository root, run `docker compose @stack stop rabbitmq`. Upload three valid PDFs and expect HTTP `202` for each. In the isolated MinIO bucket, save and remove the originals of two uploads. Wait for `pending_extraction` to reach three. Run `docker compose @stack up -d rabbitmq`. Restore one missing original after attempt 1 returns to pending and before the next claim. Expect completion on attempt 1 for the untouched upload and attempt 2 for the restored upload. Expect the remaining upload to fail on attempt 3 with `processing_unavailable` and a confirmed notification. Check that the automatic retry counter increases by three and the backlog returns to zero.
3. Run `docker compose @stack stop postgres-pgvector`. Check that the last-success timestamp stays fixed and the freshness query returns no series after the cutoff. A new upload returns HTTP `503`. Run `docker compose @stack up -d --wait postgres-pgvector`. Check that the timestamp advances and the four counts return. To test startup, start an API against the unavailable database with empty Prometheus data. Neither backlog series appears before the first successful snapshot.
4. Run `docker compose @stack stop prometheus`. Upload a valid PDF and wait for extraction to complete. Wait at least two export intervals, then run `docker compose @stack up -d --wait prometheus`. Check that fresh cumulative samples include the completion.
5. Use sentinels in the fixture filename, PDF text, and PDF metadata. Search the lifecycle JSON and Prometheus series for the sentinels and test credentials. Query `/api/v1/series` with `match[]={__name__=~"local_forge_.*|target_info"}`. Prometheus labels should contain only the bounded metric attributes and telemetry process or scope identity. Search for the document and dispatch IDs in Prometheus as well.

### Recorded outage and telemetry checks

- During the RabbitMQ outage, three accepted uploads brought the pending count to three. The one-second Prometheus range query recorded the count falling to two at 09:12:43 UTC, one at 09:12:46, and zero at 09:12:49. The restored original completed on attempt 2. The missing original failed on attempt 3 with `processing_unavailable` and a confirmed notification.
- During the PostgreSQL outage, the freshness query returned no backlog counts and the last-success timestamp stayed fixed. An upload returned `503`. The next successful snapshot restored the four counts. The observer emitted neither backlog series before its first successful snapshot.
- An upload and extraction completed with Prometheus stopped. Fresh cumulative exports included that completion after the receiver returned.
- Prometheus recorded five accepted, one rejected, and one unavailable upload. It counted three completed and three failed extraction requests, three automatic retries, and one replay. Series identified the API and two distinct worker starts. Lifecycle JSON and series labels omitted the test credentials and fixture sentinels. Prometheus also omitted the document and dispatch IDs.

## Reproduce the timing runs

Use a fresh Compose project and schema for each revision. Start PostgreSQL, MinIO, and RabbitMQ for both runs. For the enabled run, also start Prometheus, set its OTLP endpoint, and enable one API backlog observer. Use the default 10-second sampling and 5-second export intervals. Keep failure injection outside the timing runs.

Set `$timing` to the absolute path of the script in this checkout. Run it from `backend` in each revision. It starts one API and one extraction worker, then stops both. [Timing script](../backend/verification/measure_operational_visibility.py)

```powershell
# From revision d4add88
uv run --locked --env-file ../baseline.env python $timing baseline.json --port 18093
# From revision 7c2c902
uv run --locked --env-file ../enabled.env python $timing enabled.json --port 18093 --prometheus-port 29092 --export-tail-seconds 7
```

The script generates 15 one-page and 15 25-page PDFs in alternating order. It keeps up to three documents in flight through terminal status and waits 100 ms between status polls. Both client durations start just before the upload request. They end at the upload response and first terminal status response, respectively. The p95 uses nearest rank.

### Recorded timings

The host ran Windows 11 on an AMD Ryzen 7 7735HS with Python 3.14.6. Docker Desktop reported Docker 29.9.3, Compose 5.7.0, 16 logical CPUs, and 7.4 GiB of container memory. The containers ran PostgreSQL 17.12, MinIO `RELEASE.2025-10-15T17-29-55Z`, RabbitMQ 4.2.9, and Prometheus 3.5.3 for the enabled run.

| Revision | Upload median | Upload p95 | Terminal median | Terminal p95 |
| --- | ---: | ---: | ---: | ---: |
| `d4add88` | 25.280 ms | 186.431 ms | 1,350.299 ms | 1,623.420 ms |
| `7c2c902` | 24.721 ms | 151.114 ms | 1,378.502 ms | 1,824.449 ms |

Each run accepted and completed 30 documents, with zero failed uploads and zero failed status polls. The enabled upload and extraction histograms each counted 30 observations. The accepted handler durations totaled 0.716 s against 1.171 s of client upload durations. The completed extraction durations totaled 40.702 s against 43.199 s on the client, whose timer also includes time before reservation and after the terminal commit. One run per revision establishes a local baseline. A comparison against a numeric target needs repeated runs.

## Reproduce the backlog query plan

Use another empty database upgraded to head. Leave extraction workers stopped to preserve the fixture states. The fixture inserts 9,500 completed rows with saved extractions, 250 failures with confirmed notifications, and 250 backlog rows. The backlog comprises 75 upload reservations, 75 pending extractions, 75 expired claims, and 25 pending failure notifications. The pending extractions include 40 rows in retry backoff and 35 dispatch reservations. [SQL fixture](../backend/verification/seed_operational_backlog.sql)

From the repository root, point `$stack` at the disposable database's Compose project. Load the fixture and run the measurement.

```powershell
Get-Content -Raw backend/verification/seed_operational_backlog.sql |
    docker compose @stack exec -T postgres-pgvector sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
Set-Location backend
uv run --locked --env-file ../backlog.env python -m verification.measure_operational_backlog backlog-plan.json
```

The script runs the observer's SQL in a read-only transaction with a two-second statement timeout. It checks the total and per-state counts and saves the first JSON `EXPLAIN (ANALYZE, BUFFERS)` plan. Start one enabled API observer against the same fixture and compare its four Prometheus counts with the SQL counts. [Backlog measurement script](../backend/verification/measure_operational_backlog.py)

The four Prometheus counts matched the SQL counts for one API observer. Ten query executions had a median of 1.723 ms and a range of 1.385 to 2.419 ms. The first plan reported these values.

```text
Aggregate  (cost=1738.56..1738.58 rows=1 width=40) (actual time=2.403..2.403 rows=1 loops=1)
  Buffers: shared hit=1584
  ->  Seq Scan on documents  (cost=0.00..1734.00 rows=228 width=25) (actual time=0.152..2.354 rows=250 loops=1)
        Filter: ((status = ANY ('{pending,processing}'::text[])) OR ((status = 'failed'::text) AND (dispatch_at IS NOT NULL)))
        Rows Removed by Filter: 9750
        Buffers: shared hit=1584
Planning Time: 0.055 ms
Execution Time: 2.419 ms
```

## Run the backend checks

Use the isolated test stack and its metrics-disabled environment file. Run the full backend suite from `backend` with the PostgreSQL, MinIO, and RabbitMQ integration cases enabled. Keep standalone workers stopped.

```powershell
$env:DOCUMENTS_RUN_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_SCHEMA_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_CLI_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_WORKER_INTEGRATION = '1'
$env:DOCUMENTS_RUN_RETRIEVAL_INTEGRATION = '1'
uv run --locked --env-file ../operational-tests.env pytest -q -W error::DeprecationWarning
uv run --locked --env-file ../operational-tests.env alembic check
uv run --locked ruff check
uv run --locked ruff format --check
```

The final isolated suite passed 206 tests with 11 optional tests skipped. The live outage checks passed again with the review fixes applied. Alembic found no outstanding upgrade operations. Ruff lint and format checks passed.

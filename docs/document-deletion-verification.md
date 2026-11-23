# Verify document deletion

The November 23, 2026 run removed one indexed PDF through Documents. Its original, extraction, indexing job, and chunks disappeared. A new answer returned insufficient evidence for its fact. The other PDF stayed searchable, and its citation opened the correct page.

On a separate copy of the 10,000-chunk retrieval fixture, all 22 serial deletions completed. Median HTTP latency was **20.286 ms**. The cleanup endpoint reported completion a median of **960.562 ms** after acceptance. [Per-document measurements](document-deletion-baseline/samples.json)

## Set up the isolated stack

Follow the retrieval setup to start PostgreSQL, MinIO, RabbitMQ, and a dedicated Ollama with `embeddinggemma:300m` and `qwen3:4b`. Use a deletion-specific Compose project, environment file, database, bucket, RabbitMQ vhost, and free loopback ports. Apply `alembic upgrade head` through `0006_document_cleanup`. Start the API, both workers, and Vite with the API as its same-origin proxy target. The browser run used API port `18086` and Vite port `15187`. [Isolated stack setup](retrieval-verification.md#start-the-isolated-stack) · [Vite setup](retrieval-verification.md#check-the-browser-workflow)

For the functional checks, start with an empty collection. From `backend/`, run the following with the dedicated environment. It generates and uploads the two source PDFs and prints their assigned IDs.

```powershell
$deletionApi = 'http://127.0.0.1:18086'
@'
import sys

import httpx

from verification.retrieval_fixture import FIXTURES, pdf_bytes

with httpx.Client(base_url=sys.argv[1], timeout=30) as api:
    for filename, pages in FIXTURES.items():
        response = api.post(
            "/api/documents",
            files={"file": (filename, pdf_bytes(pages), "application/pdf")},
        )
        assert response.status_code == 202, response.status_code
        print(filename, response.json()["document_id"])
'@ | uv run --locked --env-file ../deletion.env python - $deletionApi
```

Wait for both PDFs to have `indexed` jobs with two chunks each. The recorded archive handbook ID was `72405b58-06fa-4603-834d-cee11c893ffd`. The terrapin guide ID was `6304a878-1900-4db3-bb96-d25263c3e74d`. [Fixture text and questions](../backend/verification/retrieval_fixture.py)

## Verify the browser workflow

1. Open Ask and submit “What is the RZK-907 inspection interval?” Check for **73 days** and a citation to page 1 of **Archive handbook.pdf**. Open the citation and compare its preview with the first page of the generated PDF. Keep the answer and preview tabs open.
2. Stop the extraction worker so the cleanup stays pending. In Documents, select **Archive handbook.pdf** and open **Delete document**. Check the filename and permanent removal copy. Cancel and check that focus returns to **Delete document** and the status endpoint still returns `409`. Repeat the keyboard path with Enter to open the dialog and Escape to close it.
3. Confirm deletion. In the browser's network panel, check for same-origin `DELETE /api/documents/{id}`, HTTP `202`, and `Location: /api/documents/{id}/deletion`. Verify the handbook disappears, the guide remains selectable, and the status reports pending. Repeat the DELETE during the pause and expect the same `202` and `Location`. To check the origin guard, send `Origin: https://outside.invalid` to the proxy before the confirmed deletion and expect `403`.
4. Restart the extraction worker. Verify that the UI reports the original PDF removed and both the status and repeated DELETE return `204`. Check that the old document status, extraction, and citation preview API routes return `404`. Reopen and reload the saved document URL. Reload the open citation tab and follow the old citation into a new tab. Verify the unavailable state on both routes.
5. Ask the inspection question again. Verify the insufficient-evidence response and absence of citation links. Ask “What bedding prevents newborn turtles from cooling down in their enclosure?” Check the answer for **fleece blanket** and open its citation. Compare the preview to page 1 of **Terrapin field guide.pdf**.
6. In PostgreSQL, count rows for each ID in `documents`, `document_index_jobs`, `document_chunks`, and `document_cleanup`, in that order. In the private MinIO bucket, list the keys for both IDs. The key format is `<document_id>.pdf`.

Chrome 157.0.8103.80 passed the cancellation, pending, completion, navigation, and question checks. Both citation previews matched their source page pixels. The deleted ID had counts `(0, 0, 0, 0)` and no MinIO key. The guide had counts `(1, 1, 2, 0)` and retained its original.

A follow-up Chrome check delayed the DELETE while the operator selected a second document. After acceptance, Back reopened the deleted document and resumed pending cleanup. The second selection stayed intact until Back, and cleanup completed after the worker restarted.

## Exercise failures and competing work

Use the functional stack and fresh uploads. Save each upload UUID. Finish each case and restore stopped services before proceeding to the next.

| Case | Reproduction | Observed result |
| --- | --- | --- |
| MinIO stopped | With a stored original and RabbitMQ running, stop extraction and run `docker compose @stack stop minio` from the repo root using the isolated stack's Compose arguments. Delete the document and start extraction. Wait for the first failed cleanup diagnostic, then start MinIO with `docker compose @stack up -d --wait minio`. | The API accepted deletion. Status stayed pending after attempt 1 reported `storage_unavailable`. Attempt 2 completed after MinIO restarted. The row and object key were absent. |
| RabbitMQ stopped | Upload a PDF, stop RabbitMQ with `docker compose @stack stop rabbitmq`, and delete the document. Leave the extraction worker running and inspect PostgreSQL and MinIO before restarting RabbitMQ. | Cleanup completed with the broker down. The endpoint returned `204`, and the row and object key were absent. |
| Worker interrupted before and after storage removal | Stop the normal extraction worker. Run it in a separate Python process with `DocumentStorage.remove_original` wrapped to exit the process immediately before the real call. Repeat with the exit immediately after the real call. In each case, restart the normal worker while the cleanup row still has a live lease. | Both runs stayed pending after the worker exited. The key was present in the before case and absent in the after case. The restarted worker waited for the 30-second lease to expire, then completed each cleanup. |
| Stale and duplicate deliveries | Save the extraction and indexing dispatch IDs from an upload that reaches indexed. After deleting it, publish each saved dispatch twice and a random dispatch once to its corresponding real queue using the normal message type. Run both workers and wait for both queues to drain. | Three deliveries per queue drained. The document, index job, chunks, and cleanup row stayed absent. |
| Concurrent PostgreSQL work | Take an `ACCESS EXCLUSIVE` table lock on `document_index_jobs` to block extraction's insert. In a separate run, lock `document_chunks` to block indexing's insert. Start deletion concurrently and use `pg_stat_activity` to confirm both the blocked insert and the DELETE waiting for the parent-row lock before releasing the table lock. Also run replay against a concurrent delete, claim cleanup with competing connections, and force a delete rollback. | Publishers and deletion resolved without deadlock. Late publications and claims could not recreate deleted rows. One worker got the cleanup claim. Rollback preserved the document and left no cleanup task. A separate upload with the same filename stayed accessible. |

The worker checks for cleanup every second when idle. Each claim has a 30-second lease. Failed storage requests schedule retries with delays of 2, 4, 8, 16, 32, and then 60 seconds. An absent object or bucket completes cleanup. The original audit treats a key with a pending cleanup record as known. [Cleanup integration tests](../backend/tests/test_document_cleanup_integration.py) · [Cascade and migration tests](../backend/tests/test_document_index_schema_integration.py)

## Reproduce the timing baseline

Use a second disposable stack. Prepare the 52 PDFs and 10,000 chunks using the retrieval fixture in benchmark mode and keep its manifest with that stack. The recorded run copied the preserved retrieval PostgreSQL and MinIO volumes with the source mounted read-only. All 52 MinIO object hashes matched the retrieval manifest. The preserved original bucket still held 52 objects after the run. [Fixture preparation](retrieval-verification.md#upload-and-measure-the-fixture) · [Recorded retrieval manifest](retrieval-baseline/manifest.json)

Use the ordinary API and one extraction worker. Stop the indexing worker after the fixture is indexed. From `backend/`, set `$deletionOutput` to the directory with the fixture manifest. The command deletes 22 originals from the configured benchmark stack.

```powershell
uv run --locked --env-file ../deletion-benchmark.env python -m verification.measure_deletion "$deletionOutput/manifest.json" "$deletionOutput/samples.json" --api http://127.0.0.1:18087
```

The script warms one HTTP connection with a collection request. It deletes **Archive handbook.pdf**, **Terrapin field guide.pdf**, odd journals **01–37**, and journal **50**, in that order. The first two have 2 chunks each, the odd journals have 200 each, and journal 50 has 196. The script checks the target rows and original before each trial, runs the DELETE, then polls the status endpoint immediately and waits 100 ms between pending responses. It starts the next trial after verifying removal in PostgreSQL and MinIO.

HTTP latency measures the request through receipt of `202`. Cleanup latency measures from receipt of `202` through the first observed `204`, including worker scheduling and the client's polling delay. The p95 uses the nearest-rank method. The timings describe this serial workload with one worker. The outage and interruption checks ran separately.

| Timed interval | Samples | Median | p95 | Range |
| --- | ---: | ---: | ---: | ---: |
| HTTP DELETE | 22 | 20.286 ms | 25.673 ms | 8.562–27.763 ms |
| Acceptance to observed cleanup | 22 | 960.562 ms | 1,065.802 ms | 859.012–1,066.582 ms |

All 22 trials passed with zero failures. The benchmark stack ended with 30 documents, 6,000 chunks, 30 MinIO originals, and zero pending cleanup rows. [Measurement script](../backend/verification/measure_deletion.py) · [Per-trial JSON](document-deletion-baseline/samples.json)

| Component | Recorded configuration |
| --- | --- |
| Host | Windows 11 Pro N build 26300, AMD Ryzen 7 7735HS with 16 logical CPUs, 15.21 GiB visible RAM |
| Docker Desktop VM | 16 logical CPUs and 7.36 GiB RAM, Docker Engine 29.9.3, Docker Compose 5.7.0 |
| Storage and broker | PostgreSQL 17.12 with pgvector 0.8.7, MinIO RELEASE.2025-10-15T17-29-55Z, RabbitMQ 4.2.9 |
| Host processes | Python 3.14.6, FastAPI 0.165.0, Uvicorn 0.54.0, Bun 1.3.14, Ollama 0.40.16 |

## Repeat the application checks

Use disposable services with no browser or app workers sharing their database or queues. The backend tests manage their own workers and fixtures. From `backend/`, run these checks with the isolated services and live Ollama.

```powershell
$env:DOCUMENTS_RUN_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_SCHEMA_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_CLI_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_WORKER_INTEGRATION = '1'
$env:DOCUMENTS_RUN_RETRIEVAL_INTEGRATION = '1'
$env:OLLAMA_RUN_EMBEDDING_SMOKE = '1'
uv run --locked --env-file ../deletion-tests.env alembic upgrade head
uv run --locked --env-file ../deletion-tests.env alembic check
uv run --locked --env-file ../deletion-tests.env pytest -q -W error::DeprecationWarning
uv run --locked ruff check .
uv run --locked ruff format --check .
```

The final backend run passed 219 tests, including the live embedding smoke tests. Nine optional legacy indexing end-to-end tests were skipped. Alembic reported no new upgrade operations. The migration rejected downgrade while cleanup was pending and allowed it with an empty queue. Ruff lint and formatting checks passed.

From `frontend/`, run the following. All 25 tests passed, and lint, type checking, and the production build passed.

```powershell
bun install --frozen-lockfile
bun run test --run
bun run lint
bun run typecheck
bun run build
```

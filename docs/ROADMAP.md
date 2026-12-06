# Local Forge roadmap

Local Forge supports one local operator, with the full PDF upload, search, answer, and citation workflow. Start with the [repository guide](../README.md) to run the app. Use this roadmap to track shipped milestones and the work that follows them.

## Completed milestones

- Development foundation. SolidJS 2.0 starter with Tailwind and SCSS, FastAPI health endpoint, and Compose definitions for PostgreSQL with pgvector and Ollama.
- Local chat streaming. `POST /api/chat` streams newline-delimited events through the Ollama service.
- Bounded PDF extraction. The original synchronous extraction endpoint uses an isolated PyMuPDF subprocess. It preserves PDF metadata and page numbers and enforces upload, page, output, and execution limits.
- Durable asynchronous PDF processing. MinIO stores originals, RabbitMQ delivers jobs, and PostgreSQL records progress and results. SolidJS displays processing status. See the design and verification below.
- Document collection and recovery. The Documents page lists saved uploads and lets an operator inspect and replay a failure. A read-only audit reports stored originals with no matching document row.
- Page-aware chunking and indexing. The indexing worker saves deterministic page chunks, local embeddings, and source coordinates. Operators can check status, retry failed jobs, and rebuild an older document index from the CLI.
- Retrieval and cited answers. Hybrid retrieval ranks indexed chunks, Ollama streams grounded answers, and citations open the original PDF page.
- Operational visibility. Committed extraction transitions produce JSON lifecycle records. Optional OpenTelemetry and Prometheus metrics show ingestion latency, retries, and backlog freshness.
- Document deletion. Documents removes a confirmed upload from the collection and future answers. The extraction worker removes the original from MinIO and retries interrupted cleanup. See the [verified milestone and baseline](document-deletion-verification.md).
- Citation highlighting. Numbered citations open the saved passage and an annotated original PDF page. Direct links preserve the mark on reload. See the [browser verification and timings](citation-highlighting-verification.md).
- Document workspace redesign. Upload recovery and search readiness travel across screens. The browser restores chat history, resolves follow-ups against fresh passages, and opens highlighted PDF sources on desktop and mobile. See the [workspace verification and timings](document-workspace-verification.md).
- Ask PDFs document scope. Readers can choose the ready PDFs that support an answer. The composer and saved turns show their scope, and stale selections prompt recovery. See the [browser checks and paired retrieval baseline](document-scope-verification.md).
- Release workspace. The shared workspace includes theme controls, Activity, and a PDF reader with page navigation and extracted text. Windows and Linux launchers verify the local services, models, workers, and frontend before reporting readiness. See the [current release checks](release-verification.md).

## Next product milestone

**Improve candidate recall across the library.** Whole-library retrieval found the expected passage for 8 of 13 answerable prompts in the archived synthetic corpus. The selected-PDF replay found 13 of 13 with the correct document supplied. Use the paired results to investigate why the five passages missed both whole-library candidate pools. [Candidate ranks](retrieval-verification.md#recorded-candidate-recall) · [Scope comparison](document-scope-verification.md#archived-retrieval-comparison)

- Keep the corpus, questions, and expected page references fixed for the initial comparison.
- Record misses by candidate branch and report the fused top five, the unanswerable control, and query timings with the proposed change.
- Verify that selected-PDF scope, deletion, and citation links still work. Adopt a retrieval change when the measured gains justify its latency and operational cost.

## Release follow-up

Track the first clean Compose-managed Ollama run separately from the product roadmap. It should download both default models into an empty model volume, verify the embedding digest, and complete a cited answer from a PDF. The launcher and the live answer have already been checked with installed models. [Release verification](release-verification.md#first-run-verification-gap)

## Later work and scope decisions

| Area | Current scope | When to revisit |
| --- | --- | --- |
| Observability | Extraction lifecycle logs and an optional Prometheus overlay. | Add Grafana, Loki, or Tempo when deeper operator diagnostics justify running them. [Observability status](observability-status.md) |
| Caching and ephemeral state | PostgreSQL, RabbitMQ, and browser state cover the current workflow. | Evaluate Redis when a measured caching or coordination need appears. |
| Shared hosting | The supported setup uses loopback for one operator. | Plan authentication, authorization, document isolation, and deployment verification together if the app needs shared hosting. |
| Image-only PDFs | Extraction uses the PDF's existing text layer. | Evaluate OCR when searchable scans become a product requirement. |

The milestone evidence below records what ran and what it measured. The [current release checks](release-verification.md) cover the latest workspace.

## Document deletion

### Acceptance and verification

- Deleted an indexed PDF through Documents. Its original, extraction, and chunks disappeared, and a new question returned insufficient evidence for its fact. A second PDF remained searchable and its citation opened the correct page.
- Verified repeat requests, stale deliveries, concurrent processing, and worker interruptions on both sides of MinIO removal. Cleanup completed during the RabbitMQ outage and retried after MinIO recovered.
- Measured 22 serial deletions from the 10,000-chunk fixture. Median HTTP latency was 20.286 ms and median time from acceptance to observed cleanup was 960.562 ms. All trials completed.
- Passed 219 backend tests with nine optional cases skipped, Alembic and Ruff checks, and 25 frontend tests with lint, type checking, and the production build.

See the [verification steps and per-document measurements](document-deletion-verification.md).

## Operational visibility

### Acceptance and verification

- Traced an invalid PDF by its returned document ID from API reservation and confirmation through the worker's claim, terminal failure, and confirmed RabbitMQ notification. The attempt count, error code, and notification dispatch matched the status response.
- Verified upload recovery, expired leases, automatic retries, replay, and duplicate or stale deliveries. The migration preserved existing extractions and left historical request timestamps unknown. Lifecycle records and metric series omitted the exercised document contents and credentials.
- Stopped RabbitMQ, PostgreSQL, and Prometheus in separate checks. RabbitMQ recovery drained three pending extractions. PostgreSQL recovery restored fresh counts. Extraction completed while Prometheus was unavailable, and cumulative metrics resumed after recovery.
- Timed 30 synthetic uploads before instrumentation and 30 with telemetry enabled. All 60 completed without failed requests. The enabled histogram counted 30 completed extractions. On 10,000 rows, the backlog query took a median of 1.723 ms and its four counts matched Prometheus.
- Passed 206 backend tests with 11 optional cases skipped. Alembic and Ruff checks passed.

See the [operator verification and baseline](operational-visibility-verification.md) for the failure trace, reproduction steps, and measurements.

## Retrieval and cited answers

### Acceptance and verification

- Uploaded 52 synthetic PDFs and let both workers publish 10,000 chunks. Exact, paraphrased, and Bulgarian questions cited their expected pages. Citation IDs and offsets matched PostgreSQL and the saved extraction. An out-of-corpus question returned insufficient evidence.
- Followed a streamed citation in Chrome. The PNG matched the original page on navigation and reload, and the answer stayed open in its original tab. A blank page matched its original raster. An instruction-like excerpt produced only valid same-origin citation links.
- Verified the cosine HNSW and full-text GIN candidate plans under production planner settings. Recorded 30 warm and three model-cold live answers with their citations, previews, and model residency. The warm median to first validated paragraph was 839 ms on the RTX 4050 Laptop GPU.
- Replayed 13 answerable English and Bulgarian prompts against the archived 10,000 chunks. Eight expected passages reached the candidate pool and the fused top five. Five missed both pools, including the documented terrapin paraphrase. The next retrieval experiment targets candidate recall. [Candidate recall and ranks](retrieval-verification.md#recorded-candidate-recall)
- Passed 191 backend tests against the isolated stack, including the existing chat contract. Eleven optional cases were skipped. Both live embedding smoke tests passed separately. Alembic and Ruff checks passed.
- Passed 21 frontend tests, lint, TypeScript checks, and the production build.

See [retrieval verification and measurements](retrieval-verification.md) for the reproduction steps, baseline, and observed recall limit.

## Page-aware chunking and indexing

### Acceptance and verification

- Upgraded a saved, undated extraction from `0003_document_collection` and read the same response at its original URL. Uploaded a new 25-page PDF and verified both chunk sets against their extraction responses, including stable IDs, multilingual text, and an empty page.
- Verified the `vector(768)` column, cosine HNSW index, and GIN index using the `simple` text search configuration. Both query forms returned the expected chunk ID and page offsets, and PostgreSQL used the corresponding indexes with sequential scans disabled for the small fixture set.
- Stopped Ollama and confirmed a new upload completed extraction while indexing exhausted three attempts. The CLI scheduled a retry with RabbitMQ stopped. The indexing worker processed that retry after RabbitMQ restarted, and the extraction stayed readable throughout.
- Killed the indexing worker during a blocked PostgreSQL chunk write and terminated its identified database session before releasing the test lock. No partial chunk set became visible. After the lease expired, the store rejected the stale publication and a new dispatch indexed the complete document. Stale and duplicate RabbitMQ deliveries preserved the published rows and attempt count.
- Rebuilt a revision 1 PDF into five revision 2 chunks. The selected PDF disappeared from new answers while its saved extraction, original, and existing range link stayed readable. The second PDF stayed searchable. Repeated requests during a RabbitMQ outage converged on one job. A failure-token retry and an interrupted rebuild both recovered through the existing worker.
- Verified three deletion races on PostgreSQL with observed lock waits. Deletion succeeded before and after rebuild scheduling, and while a replacement publication was blocked. Late RabbitMQ deliveries left the deleted document and index absent.

See the [verification and baseline](indexing-verification.md) for the reproduction steps and local measurements.

## Document collection and recovery

The collection uses a partial PostgreSQL index for confirmed uploads, ordered by upload time and document ID. Older rows keep a null upload time and follow dated uploads. Replay uses the terminal dispatch ID as the failure token and waits for the persisted notification confirmation before scheduling a new dispatch under the same document ID. The audit checks every batch of keys against PostgreSQL, where any document row protects its original.

### Acceptance and verification

- Traversed tied timestamps and undated rows exactly once while inserting an upload ahead of the cursor. Opened a pre-migration extraction after upgrading from `0002_upload_reservations`. Verified bounded summaries, generic database errors, and exclusion of unconfirmed reservations until recovery.
- In a fresh Chromium session, opened an older extraction from the second page. Verified that reload and Back restore the selection and Home clears it. Uploaded a PDF, replayed its transient failure, and opened the resulting extraction under the original URL. SolidJS tests verified that an accepted replay continues updating the collection after a different document is selected.
- Issued concurrent replays against PostgreSQL and observed one `202` and one `409`. The worker ignored a stale delivery, and a delayed request with the same token conflicted after a new failure. The browser replay committed with RabbitMQ stopped and completed after RabbitMQ restarted.
- Verified the audit against MinIO and PostgreSQL with absent and empty buckets, unrelated keys, and confirmed, failed, and reserved documents. Every fixture object's size and ETag matched after both a successful audit and an interrupted audit.

### Local baseline

Measured on Windows 11 with an AMD Ryzen 7 7735HS and Docker Desktop running Linux containers with 16 logical CPUs and 7.4 GiB of memory. The isolated Compose project ran PostgreSQL 17.12, MinIO, and RabbitMQ. The FastAPI process ran on the host and used the default connection pool and timeouts. The benchmarks ran without a worker.

The collection fixture contained 10,000 confirmed summaries, each for a 128-byte upload. Of these, 8,000 shared timestamps in groups of 20 and 2,000 had no upload time. A 400-request warm-up traversed all 10,000 unique IDs at the default page size of 25. The HTTP client reused its connection and rotated among the three positions for 60 requests each. All 580 responses succeeded and returned 25 summaries each.

| Cursor position | Median | p95 | Range |
| --- | ---: | ---: | ---: |
| First page | 6.389 ms | 6.925 ms | 5.685–7.366 ms |
| After 7,000 rows, dated | 6.801 ms | 7.822 ms | 6.293–9.062 ms |
| After 9,500 rows, undated | 6.643 ms | 7.499 ms | 6.138–7.673 ms |

`EXPLAIN (ANALYZE, BUFFERS)` showed a `Limit` over an `Index Scan using ix_documents_collection` in all three cases. Each plan read 26 rows without a sort.

| Cursor position | Index condition | Shared buffer hits | Execution time |
| --- | --- | ---: | ---: |
| First page | Full index order | 6 | 0.025 ms |
| Dated | `ROW(uploaded_at, document_id) < ROW(cursor_time, cursor_id)` | 7 | 0.042 ms |
| Undated | `uploaded_at IS NULL AND document_id < cursor_id` | 27 | 0.039 ms |

The audit scanned 1,000 objects of 128 bytes each, with 500 matched and 500 unmatched IDs interleaved by key. PostgreSQL lookups used batches of 200 IDs. Five `python -m audit_originals` processes each printed the expected 500 candidates. Including Python startup, the median was 1,408 ms and the range was 1,381–1,592 ms. All 1,000 ETags and sizes matched after the scans.

## Asynchronous PDF processing

### Design

1. `POST /api/documents` accepts one bounded PDF and commits a PostgreSQL reservation for its ID before writing the original to a private MinIO bucket. After MinIO confirms the write, the API schedules dispatch in a second transaction and returns `202 Accepted` with a status URL. If the API stops between the MinIO write and dispatch, the worker verifies the stored object and schedules dispatch under the reserved ID. `GET /api/documents/{id}` reports status and `GET /api/documents/{id}/extraction` serves the result when ready.
2. PostgreSQL owns the processing state. A document row includes the next dispatch time, attempt count, dispatch ID, and processing lease. The initial dispatch is recorded in the same transaction as the document. The worker relays due rows with `FOR UPDATE SKIP LOCKED`, using persistent messages, mandatory routing, and publisher confirms. Pending rows remain eligible for periodic redispatch until a worker claims them. This covers interrupted dispatch and loss of an unclaimed broker delivery. [PostgreSQL locking clause](https://www.postgresql.org/docs/17/sql-select.html#SQL-FOR-UPDATE-SHARE) · [RabbitMQ confirms and acknowledgements](https://www.rabbitmq.com/docs/confirms)
3. RabbitMQ carries the document and dispatch IDs. A Python worker claims the matching pending row in a short transaction, increments its attempt count, downloads the original, and calls the existing bounded subprocess. It commits the extraction and completed state together. An expired lease schedules a fresh dispatch or fails the document if the last attempt was exhausted. Only the current dispatch ID with a live lease can save an extraction outcome. The worker acknowledges the message after the database outcome is durable.
4. Invalid PDFs fail immediately. Operational failures and expired claims receive bounded attempts with backoff. Terminal state and dead-letter dispatch are recorded atomically. The relay publishes a failure notification to a durable dead-letter queue and clears the dispatch after confirmation. Duplicate broker messages can occur around confirms. Document IDs and dispatch IDs let consumers recognize duplicates.
5. The SolidJS home route uploads a PDF and polls status. It preserves the document URL across reloads and displays pending, processing, completed, and failed states.

### Technical dependencies

- PostgreSQL 17 and pgvector from the existing Compose service, with SQLAlchemy 2, psycopg, and Alembic for persistence and migration.
- MinIO for originals and RabbitMQ for durable job and dead-letter queues. The worker runs independently of FastAPI. The frontend reaches only FastAPI.
- The existing PyMuPDF extraction and its subprocess contract, including page numbers, PDF metadata, and resource limits. Extracted text and metadata are persisted together in PostgreSQL.
- The local MinIO image builds from a pinned Community Edition source release. The worker uses aio-pika for mandatory routing, publisher confirms, and manual acknowledgements. [MinIO release](https://github.com/minio/minio/releases/tag/RELEASE.2025-10-15T17-29-55Z) · [aio-pika API](https://docs.aio-pika.com/apidoc.html)

### Architectural decisions and trade-offs

- Store the dispatch on the document row. Each document has one active processing generation, so a separate event table would require coordination without serving another consumer. PostgreSQL-only claiming would make RabbitMQ advisory. Here only a broker delivery can start extraction.
- Reserve the document ID before writing the original. The first recovery check is due after 30 seconds. If storage cannot confirm the original, the worker retains the reservation and checks again after five minutes so a delayed write can still be recovered. Only confirmed originals become eligible for extraction.
- Have the application persist dead-letter intent before publishing it. RabbitMQ's default broker dead-letter forwarding has weaker delivery guarantees. [RabbitMQ dead-lettering](https://www.rabbitmq.com/docs/dlx)

### Acceptance and verification

- [x] A live browser upload returned `202` while both RabbitMQ and the worker were stopped. The integration test compared the byte-for-byte original with the object in MinIO. Its checksum and the persisted extraction also survived a restart of all three services.
- [x] Starting RabbitMQ and the worker completed the pending browser upload. A fresh API client read persisted extraction metadata and ordered page references after the worker stopped.
- [x] Integration tests covered duplicate delivery, an expired lease, a transient object read failure, invalid PDFs, and exhausted retries. Terminal failures appeared in PostgreSQL and RabbitMQ's dead-letter queue.
- [x] A regression test interrupted the upload after the MinIO write. The worker recovered the original and completed extraction under the same document ID.
- [x] The existing extraction remained readable after applying the reservation migration. A running worker reconnected after a RabbitMQ restart and processed an upload accepted during the outage.
- [x] SolidJS tests and a browser smoke check covered status updates, reload, and failure messages.
- [x] The backend suite passed all 27 tests against PostgreSQL, MinIO, and RabbitMQ with deprecation warnings treated as errors. Alembic and Ruff checks passed. Frontend lint, TypeScript, four Vitest tests, and the production build passed during the initial milestone.

The first MinIO build downloads the Go toolchain and source dependencies. Reuse Docker's build cache for repeat checks and use an isolated Compose project for tests that inject failures or stop RabbitMQ.

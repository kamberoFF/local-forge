# Local Forge roadmap

## Completed milestones

- Development foundation. SolidJS 2.0 starter with Tailwind and SCSS, FastAPI health endpoint, and Compose definitions for PostgreSQL with pgvector and Ollama.
- Local chat streaming. `POST /api/chat` streams newline-delimited events through the Ollama service.
- Bounded PDF extraction. The original synchronous extraction endpoint uses an isolated PyMuPDF subprocess. It preserves PDF metadata and page numbers and enforces upload, page, output, and execution limits.
- Durable asynchronous PDF processing. MinIO stores originals, RabbitMQ delivers jobs, and PostgreSQL records progress and results. SolidJS displays processing status. See the design and verification below.

## Current milestone · Document collection and recovery

Ready for design. Start with a paginated list of persisted documents and failed-job details. Follow with an explicit operator action to replay a failed document and a way to audit originals from before upload reservations.

- Dependencies. The document status and extraction APIs, durable dispatch, and stable MinIO object keys.
- Acceptance. A fresh browser can find an earlier upload and open its extraction. An operator can inspect a failure and replay it under the same document ID. Repeated replay requests converge to one active job. Reconciliation keeps any original still referenced by PostgreSQL.

## Upcoming milestones

1. Page-aware chunking and indexing. Persist stable chunk IDs and page references, select a local embedding model, and index chunks in pgvector and PostgreSQL full-text search. Accept when repeated indexing converges and chunks retain their source coordinates.
2. Retrieval and cited answers. Add hybrid retrieval and stream an Ollama answer grounded in indexed documents. Add page previews for citation targets. Accept when known queries retrieve expected sources and citations navigate to the original page.
3. Operational visibility. Instrument ingestion latency, retries, and backlog across API and worker. Accept when a failed document can be traced from upload to terminal outcome through its document ID.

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

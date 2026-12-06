## Document Intelligence

The backend runs the document API, background workers, and local model integrations. Read the [backend README](README.md) when working on an API contract, worker, migration, or recovery command.

Keep API endpoints thin and document-processing logic separate from HTTP handlers.

Keep PDF extraction and indexing asynchronous. PostgreSQL owns job state and RabbitMQ delivers jobs to both workers. Preserve retry, duplicate delivery, and interruption recovery when changing those workflows.

Keep Ollama integration isolated behind a dedicated service.

Preserve source document identifiers, page references, extraction metadata, and text offsets through retrieval and citations.

Treat uploaded files and extracted content as untrusted input.

Keep changes within the requested milestone. See the [roadmap](../docs/ROADMAP.md) for completed and planned work.

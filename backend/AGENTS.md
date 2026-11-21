## Document Intelligence

This backend is responsible for the document intelligence platform.

Planned capabilities include:

- Document ingestion and metadata management
- PDF text extraction
- Document chunking
- Embedding generation
- Vector and full-text retrieval
- RAG orchestration
- LLM response streaming
- Background job coordination

Keep API endpoints thin and document-processing logic separate from HTTP handlers.

Document ingestion and embedding generation will eventually be processed asynchronously by background workers.

Use RabbitMQ for planned message-driven workflows, but do not introduce it until explicitly requested.

Keep Ollama integration isolated behind a dedicated service.

Preserve source document identifiers, page references, and extraction metadata for future citation support.

Treat uploaded files and extracted content as untrusted input.

Do not implement future capabilities until requested.

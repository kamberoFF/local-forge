# Local Forge

Local Forge is a document workspace that runs on your machine. Upload PDFs, ask questions across the library or a selected set of files, and open the highlighted evidence on the original page. You can also use General chat with the local Ollama model.

## Run a demo

Clone the repository with a GitHub account that has access.

```bash
git clone https://github.com/kamberoFF/local-forge.git
cd local-forge
```

Install Docker with Compose, uv, and Bun, then start Docker. uv can install the Python version in `backend/.python-version`. The first run uses the network to download dependencies, container images, and model weights. [Docker](https://docs.docker.com/compose/install/) · [uv](https://docs.astral.sh/uv/getting-started/installation/) · [Bun](https://bun.sh/docs/installation)

On Windows, run this from the repository root in PowerShell.

```powershell
.\scripts\local-forge.ps1 start
```

On Linux, run this from the repository root.

```bash
bash scripts/local-forge.sh start
```

The launcher creates `.env` with random local passwords, installs dependencies from the lockfiles, starts Compose, downloads missing Ollama models, and applies the database migrations. It reports ready after both workers subscribe to RabbitMQ and the frontend reaches the document API.

1. Open [Local Forge](http://127.0.0.1:3000) when the launcher reports ready.
2. Upload a PDF with selectable text and wait for **Ready to ask**. For a first demo, choose a short document you can share and a fact you can verify.
3. Choose **Ask about this PDF**, ask about that fact, and open a numbered citation. The preview shows the page and its supporting passage.
4. Open **Activity** to follow extraction and indexing or inspect a processing failure. Choose **General chat** to chat without searching the PDF library.

The default PDF limits are 10 MiB and 200 pages. [Processing limits](backend/README.md#environment-variables)

The default models are `qwen3:4b` for chat and `embeddinggemma:300m` for indexing and retrieval. The Compose Ollama service uses the CPU. The sample `.env` gives cold replies up to four minutes. [Local embeddings](backend/README.md#local-embeddings)

### Manage the local stack

Pass these commands to the same launcher you used to start the app. For example, run `.\scripts\local-forge.ps1 status` on Windows or `bash scripts/local-forge.sh status` on Linux.

| Command | What it does |
| --- | --- |
| `setup` | Creates `.env` if needed and installs locked dependencies. |
| `start` | Starts the app and supervises its processes in your terminal. |
| `status` | Shows the current stage and the log directory under `.local-forge/logs/`. |
| `stop` | Stops the app processes. Pressing **Ctrl+C** in the launcher terminal does the same. |
| `stop --infra` | Also stops the checkout's Compose services. Named volumes retain documents, database records, and models. |

If port 8000 or 3000 is busy, pass `start --api-port 8001 --ui-port 3001`. Set the infrastructure ports in `.env` before first start if they are busy. For a second checkout, set a distinct `LOCAL_FORGE_PROJECT` and choose distinct infrastructure and application ports. [Ports and settings](docs/local-development.md#choose-a-local-configuration)

If you already run Ollama locally, add `--native-ollama` to `start`. Pull both models into that server first. Set `OLLAMA_BASE_URL` and `OLLAMA_EMBEDDING_BASE_URL` if it listens on a custom loopback port. [Use native Ollama](docs/local-development.md#run-document-indexing)

### Troubleshoot a first run

| Symptom | Where to look |
| --- | --- |
| Startup stops before ready | Run `status` and open the failed stage's log. For a Compose failure, inspect `container-logs.log` in the same attempt. |
| The UI loads but the document library does not | Check that the frontend can reach `/api/documents` and that the API started with the same database settings you migrated. |
| A PDF stays queued or needs attention | Open **Activity** for the failure and any available recovery action. Check `extraction.log` or `indexing.log` for that stage. |
| Cold chat replies time out | Try a local Ollama server with GPU support, or adjust `OLLAMA_READ_TIMEOUT` and `OLLAMA_GENERATION_TIMEOUT` in `.env` and restart the app. |
| A PDF has no searchable text | Use a PDF with a text layer. Image-only pages need OCR before upload. |

## Architecture

```mermaid
flowchart LR
    UI[SolidJS workspace] --> API[FastAPI]
    API --> Originals[MinIO originals]
    API --> State[PostgreSQL and pgvector]
    Workers[Extraction and indexing workers] <--> Queue[RabbitMQ]
    Workers --> Originals
    Workers --> State
    Workers --> Ollama[Local Ollama]
    API --> Ollama
```

FastAPI reserves the upload in PostgreSQL before saving the original to MinIO. PostgreSQL records durable job state and RabbitMQ delivers jobs to the workers. The extraction worker saves page text and metadata. The indexing worker publishes page-aware chunks and embeddings. Ask PDFs combines vector similarity and full-text search, then streams answers with citations that link to the saved page and passage.

The supported setup is for one local operator. The API binds to loopback and has no authentication. Chat history lives in the current browser's IndexedDB. Uploaded PDFs and processed data live in local service volumes. [Backend architecture and API](backend/README.md) · [Browser storage](frontend/README.md#browser-state)

## Find your way around

| Start here | What you will find |
| --- | --- |
| [Frontend README](frontend/README.md) | Pages, state ownership, API proxy, development commands, and UI tests. |
| [Backend README](backend/README.md) | API contracts, worker entry points, migrations, storage, and recovery commands. |
| [Local development and operations](docs/local-development.md) | Ports, manual startup, isolated integration tests, and metrics. |
| [Roadmap](docs/ROADMAP.md) | Shipped milestones, the next retrieval milestone, and longer-term decisions. |
| [Release verification](docs/release-verification.md) | Browser checks, launcher checks, and the scope of CI. |
| [Observability](docs/observability-status.md) | Lifecycle logs, metrics, and current monitoring scope. |
| [Compose definitions](compose.yaml) | PostgreSQL and Ollama, with overlays for [document processing](compose.ingestion.yaml) and [metrics](compose.metrics.yaml). |

## Project status

The upload-to-citation workflow, scoped questions, deletion, and local recovery are implemented. The next product milestone focuses on finding better candidate passages when the user does not know which PDF contains the answer. The current retrieval baseline and the remaining release checks are in the [roadmap](docs/ROADMAP.md#next-product-milestone).

Run the [local code checks](docs/local-development.md#run-the-code-checks) before changing the app. GitHub Actions runs the [Windows and Linux code checks](.github/workflows/checks.yml). Use the [isolated browser check](docs/release-verification.md#browser-checks) for changes to upload, recovery, chat, or citations.

## Repository license

The Local Forge source is available for review. The project grants no general license to reuse, modify, or redistribute its original code. Bundled third-party material retains its own licenses. [Outfit](frontend/public/fonts/outfit-OFL.txt) · [Work Sans](frontend/public/fonts/work-sans-OFL.txt) · [SolidJS documentation excerpt](docs/licenses/solidjs-MIT.txt)

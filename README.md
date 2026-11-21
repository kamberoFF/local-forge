# Local Forge

Local Forge is a self-hosted document intelligence platform. This development milestone includes the SolidJS frontend, PostgreSQL with pgvector, and a FastAPI endpoint that streams local chat replies from Ollama.

## Start local development

Install Docker Desktop with Compose, uv, and Bun. uv uses the Python 3.14 version declared in `backend/.python-version`.

1. Start Docker Desktop. From the repository root, copy the environment template if you need a `.env` file.

   ```powershell
   if (-not (Test-Path .env)) { Copy-Item .env.example .env }
   ```

   Set `POSTGRES_PASSWORD` in `.env`. From the host, connect to PostgreSQL at `127.0.0.1:5433` and Ollama at `127.0.0.1:11434`. To change either host port, set `POSTGRES_PORT` or `OLLAMA_PORT` in `.env`. PostgreSQL listens on port 5432 inside the container.

2. Start the services, then download the default chat model once.

   ```powershell
   docker compose up -d --wait
   docker compose exec ollama-inference ollama pull qwen3:4b
   ```

   Docker Desktop groups `postgres-pgvector` and `ollama-inference` under `local-forge`. The Ollama service runs on CPU and stores the 2.5 GB model in a named volume. To use a local GPU-enabled Ollama instance, run `docker compose up -d --wait postgres-pgvector` and run `ollama pull qwen3:4b` on your host. See the [Ollama Windows setup](https://docs.ollama.com/windows).

3. Start FastAPI in a terminal from the repository root.

   ```powershell
   cd backend
   uv sync --locked
   uv run --locked fastapi dev
   ```

   The API serves its interactive documentation at `http://127.0.0.1:8000/docs`. To use a different Ollama port or model, set `OLLAMA_BASE_URL` or `OLLAMA_MODEL` in this terminal before starting FastAPI. See the [backend settings and chat contract](backend/README.md).

4. Start the frontend in another terminal from the repository root.

   ```powershell
   cd frontend
   bun install --frozen-lockfile
   bun run dev
   ```

   Vite prints the frontend URL, usually `http://localhost:3000`.

## Verify the services

From the repository root, check pgvector and the model.

```powershell
docker compose exec -T postgres-pgvector sh -c 'exec psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh "SELECT '[1,2,3]'::vector;"
docker compose exec ollama-inference ollama list
```

The query prints `[1,2,3]`. The root `compose.yaml` mounts `docker/postgres/initdb/001-enable-pgvector.sql`, which PostgreSQL runs on a fresh volume. To enable pgvector in an existing development database, replace the select statement with `CREATE EXTENSION IF NOT EXISTS vector;`.

With FastAPI running, check its health and send a chat prompt. The response prints `delta` events as text arrives and ends with a `done` event.

```powershell
curl.exe --fail http://127.0.0.1:8000/health
'{"prompt":"Say hello in one short sentence."}' |
  curl.exe --fail-with-body --no-buffer -H "Content-Type: application/json" --data-binary '@-' http://127.0.0.1:8000/api/chat
```

Cold starts can take longer while Ollama loads the model. When you finish, use `docker compose stop` to stop the services and keep their data.

## Run the code checks

From `backend/`:

```powershell
uv run --locked pytest
uv run --locked ruff check
uv run --locked ruff format --check
```

From `frontend/`:

```powershell
bun run lint
bun run typecheck
bun run test --run
bun run build
```

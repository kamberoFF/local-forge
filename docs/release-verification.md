# Verify the current workspace

## Browser checks

Start the app against an isolated Compose project with its own ports and empty database. Use the launcher from a separate checkout. The browser check uploads two generated PDFs and one damaged fixture, then requests deletion of those fixtures when it finishes.

With Chrome installed, run this command from `backend/`. Set `--origin` to the isolated frontend's URL if it uses a different port.

```bash
uv run --locked --with playwright==1.65.2 python -m verification.check_release_browser
```

Add `--live` to send the scoped answer request to Ollama. The default supplies a controlled streamed reply and uses the running API for upload, extraction, indexing, the full PDF reader, and source previews. The sample environment allows four minutes for a cold CPU reply. Use the [Ollama timeout settings](../backend/README.md#environment-variables) to adjust that limit or use a local GPU runner.

The desktop check opens upload from an empty Ask PDFs screen, jumps between extracted pages, examines an actual extraction failure in Activity, submits a question scoped to two PDFs, and opens and closes its highlighted source. The mobile check reloads the direct source link, changes themes, opens the keyboard-accessible sidebar, and copies a streamed Markdown answer with a table and code block.

## Launch and diagnose the app

Use the [quickstart](../README.md#run-a-demo) from a clean checkout. Use the same entry point for each command.

- Start with `setup`, then repeat it. The launcher should keep the existing `.env` and use the locked dependencies on both runs.
- Run `start`. Wait for the ready message and request `/api/documents` through the frontend. The readiness check covers the same API path after both workers subscribe to RabbitMQ.
- From a second terminal, run `status` and try to start the same checkout again. The active launcher should report its log directory, and the second start should exit with an error.
- Run `stop` from the second terminal. Check that the frontend and API ports are released. Run `start` again to reuse the existing data and models.
- Use `stop --infra` to stop the checkout's Compose services and keep their named volumes.

The [historical workspace checks](document-workspace-verification.md), [document scope checks](document-scope-verification.md), and [retrieval baseline](retrieval-verification.md) capture behavior and measurements from earlier revisions.

## Release candidate checks

- Chromium passed the current desktop and mobile journeys with controlled answer streams and live document storage, extraction, indexing, and preview services.
- PowerShell and Bash reached readiness against separate Compose projects. The Bash run used a Debian container with Docker Desktop as its engine. A duplicate Windows start reported the active launcher. The Linux stop command closed the app and halted the checkout's Compose services.
- The local code checks passed 245 backend tests and 85 frontend tests. The default backend run skipped 94 opt-in integration, model, and benchmark cases. Ruff, TypeScript, Oxlint, and the production frontend build passed.

## GitHub Actions

The [Code checks workflow](../.github/workflows/checks.yml) installs locked dependencies on Windows and Ubuntu, checks Python and TypeScript, runs the default test suites, builds the frontend, and runs each platform's launcher `status` command. It runs on pushes and pull requests, and you can run it from the Actions tab. Exercise local services and browser behavior with the [browser checks](#browser-checks) and [isolated integration tests](local-development.md#run-integration-tests).

## First-run verification gap

Startup with installed models, the managed Ollama model inventory, and a live cited answer have been checked. The empty-volume Compose path still needs a single end-to-end cold run that downloads both models, checks their inventory and the embedding digest, then uploads, indexes, and asks about a PDF. Use a separate Compose project and free ports to keep existing model and document volumes available. [Isolated configuration](local-development.md#choose-a-local-configuration)

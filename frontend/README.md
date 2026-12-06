# Local Forge frontend

The SolidJS 2.0 workspace handles PDF uploads, processing feedback, chat, and source previews. [Project quickstart](../README.md#run-a-demo) · [Backend API](../backend/README.md)

## Run the frontend

The project launcher starts Vite with the correct API URL. For frontend-only development, [start the backend](../docs/local-development.md#start-the-app) separately, then run these commands from `frontend/`.

```bash
bun install --frozen-lockfile
bun run dev --host 127.0.0.1 --port 3000 --strictPort
```

Open [the workspace](http://127.0.0.1:3000). Vite proxies `/api` to `http://127.0.0.1:8000`. If the API uses another port, set `VITE_API_PROXY_TARGET` before starting Vite.

```powershell
$env:VITE_API_PROXY_TARGET = 'http://127.0.0.1:8001'
bun run dev --host 127.0.0.1 --port 3000 --strictPort
```

```bash
VITE_API_PROXY_TARGET=http://127.0.0.1:8001 bun run dev --host 127.0.0.1 --port 3000 --strictPort
```

## Workspace routes

| Route | What you can do |
| --- | --- |
| `/` | Upload, select, recover, or delete a PDF. Open Activity from the workspace header. |
| `/?document=<id>` | Open a document's saved status and readiness. |
| `/ask?mode=pdfs` | Ask across the library or select up to 20 ready PDFs. |
| `/ask?mode=general` | Chat with the local model outside the PDF workflow. |
| `/documents/<id>/` | Read the original pages and their extracted text. |
| `/documents/<id>/pages/<page>` | Open a shareable source page. Optional `start` and `end` query parameters identify the highlighted part of the text. |

## Where to make changes

| Area | Start here |
| --- | --- |
| App providers and navigation | [App](src/App.tsx), [router](src/router.ts), and [workspace shell](src/features/chat/WorkspaceShell.tsx) |
| Upload, document state, Activity | [Document features](src/features/documents/) and [library route](src/routes/index.tsx) |
| Chat, streams, and persistence | [Chat features](src/features/chat/), [Ask route](src/routes/ask.tsx), and [document answer API](src/features/documents/answer-api.ts) |
| Source and reader state | [Document routes](src/routes/documents/) and [source preview](src/features/documents/SourcePreview.tsx) |
| Theme and styling | [Theme settings](src/theme.ts), [app styles](src/App.css), and [Vite configuration](vite.config.ts) |

Vite's SolidJS 2.0 plugin generates the app entry, and filesystem routing generates the route declarations. Put new routes in `src/routes/` and keep API calls in the feature modules. Tailwind CSS utilities and shared styles live in `src/App.css`. [Frontend conventions and SolidJS 2.0 primer](AGENTS.md)

## Browser state

- IndexedDB stores conversations, saved answers and citations, and the selected chat on the current browser origin.
- Session storage tracks a pending upload attempt so the browser can recover it after a reload in the same tab. If you need to resend the file, select the same PDF again.
- Local storage keeps appearance and workspace preferences. PostgreSQL and MinIO hold the document library and originals.

## Check and build the frontend

From `frontend/`, run the same code checks as the repository workflow.

```bash
bun run lint
bun run typecheck
bun run test --run
bun run build
```

The Vitest suites cover the workspace shell, document upload and recovery, and chat and citation behavior. Run `bun run test` for watch mode. Use the [Chromium checks](../docs/release-verification.md#browser-checks) to test browser navigation and source previews with a running backend.

`bun run build` writes the static client to `dist/client/`. Run `bun run serve` to preview the build locally. For a static server, forward `/api` to FastAPI on the same origin and serve `dist/client/index.html` for client-side navigation such as `/ask` and direct citation links. Use a secure browser context for chat, such as loopback during development.

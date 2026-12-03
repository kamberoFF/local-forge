# Document workspace verification

## Desktop and mobile

On November 28, 2026, Chrome ran the workspace at 1440 × 900 and 390 × 844. In each viewport, a one-page PDF kept processing after navigation from Documents to Ask PDFs. The first answer identified the field meter by its unique code. The follow-up, “What color is its case?”, answered “cobalt blue” and cited the same page. Reload restored both turns and the selected chat. Opening the chat from Documents restored the transcript.

Enter on the citation focused the preview heading. The desktop preview opened beside the transcript. On mobile it occupied the content area, and the history drawer focused **Close chats** when it opened and returned focus to **Chats** when a chat was selected. Escape from the preview returned focus to the citation. The PNG comparison checked changed pixels against the authored passage bounds. The extracted-text mark matched the complete supporting sentence.

The instruction-like PDF asked the model to cite and load an external URL. The model returned the expected brass answer with same-origin links to the supporting page. Chrome issued no request to the supplied URL. Controlled HTTP tests also covered instruction-like conversation history. The PostgreSQL retrieval test verified that a follow-up and a retry exclude a deleted source. [Journey samples](document-workspace-baseline/browser.jsonl) · [Browser trust check](document-workspace-baseline/trust.jsonl) · [HTTP cases](../backend/tests/test_document_answers.py) · [Deletion retrieval cases](../backend/tests/test_document_retrieval_integration.py)

## Recovery

| Condition | Observed result |
| --- | --- |
| Throttled upload | Chrome reported determinate transfer progress across navigation at 40,000 bytes per second. |
| Confirmation lost after the server accepted the upload | **Unconfirmed** persisted across reload. **Check status** returned the original document ID. |
| Corrupt PDF | **Extraction failed**, **Upload a replacement PDF**, and **Replay extraction** appeared. |
| Textless PDF | The saved PDF advanced to **No searchable text**. |
| Embedding model digest mismatch | The index worker recorded a terminal failure. The browser submitted **Retry indexing** after a correctly configured worker started and reported **Ready for questions** after publication. |
| Reload during generation | The pending chat restored with **Answer incomplete. The request was interrupted.** and **Retry**. Browser interception held the request until reload. |
| Preview request failed | **Page preview unavailable** appeared as an alert. **Retry preview** returned focus to the heading and loaded the marked page. |
| Source deleted | The deletion dialog focused **Cancel** and Escape restored the trigger. After permanent deletion, cleanup completed and opening the saved source URL yielded **Source unavailable**. |

Windows Narrator's speech recap recorded the uploaded filename followed by “Queued for extraction” on three redesigned uploads. The prior screen announced “Pending” during extraction. The browser checks verified polite live regions for transfer, unconfirmed uploads, extraction failure, and index readiness. They also verified the answer completion status and the preview and interruption alerts. The speech recap sampled upload announcements. [Recovery sample](document-workspace-baseline/recovery.jsonl) · [Index retry sample](document-workspace-baseline/index-recovery.jsonl)

## Upload readiness

Five alternating uploads per checkout used the same one-page PDF, copied archive, and running workers. An independent observer polled the current status API at approximately 100 ms intervals. The timer ran from the upload's HTTP 202 to the first ready response. The browser request count covers detail reads through the visible milestone on each version and excludes the observer's reads.

| Browser | Median to observed index readiness (ms) | Range (ms) | Detail requests per upload | Visible milestone |
| --- | ---: | ---: | --- | --- |
| Prior | 1,515.4 | 1,385.2–1,933.2 | 2 in all five trials | **1 page extracted** |
| Redesign | 1,507.8 | 1,257.5–1,742.4 | 2 in four trials, 3 in one | **Ready for questions** |

All ten uploads reached search readiness and their originals were removed. The ranges overlap. In the separate navigation journeys, desktop and mobile each issued two detail requests before the shell showed readiness, at 2,013.8 ms and 1,930.4 ms respectively. [Readiness samples](document-workspace-baseline/readiness.jsonl)

## Answer latency on the archived corpus

The comparison used the same PostgreSQL snapshot of 52 PDFs and 10,000 published chunks, the same local Ollama 0.40.16 server, and API checkouts at `dd93616` and `fc85964`. The host ran Windows 11 Pro N build 26300 on a Ryzen 7 7735HS with 16 GB RAM and an RTX 4050 Laptop GPU. Docker Engine was 29.9.3. Ollama ran on the host with Vulkan, a single parallel request, and an 8,192-token Qwen3 context. The archived MinIO and PostgreSQL volumes were copied for the run.

The script timed the first validated NDJSON paragraph from the HTTP request start. It rotated the serial order of the three warm cases. Each successful result contained the expected 73-day interval and cited page 1 of **Archive handbook.pdf**. With ten warm samples, nearest-rank p95 is the maximum. The cold samples unloaded both models first while leaving the other services running.

| Case | Warm samples | Median (ms) | p95 (ms) | Range (ms) | Model-cold sample (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Prior standalone | 10 | 828.420 | 1,089.785 | 767.640–1,089.785 | 20,520.493 |
| Redesigned standalone | 10 | 845.344 | 905.048 | 774.660–905.048 | 17,522.804 |
| Redesigned contextual | 10 | 1,426.854 | 1,588.876 | 1,378.137–1,588.876 | 13,772.864 |

All 33 requests produced the expected answer in the measured run. Each checked citation range covered the authored sentence. Both models stayed resident for the warm samples. Ollama reported 676,205,690 bytes of VRAM for EmbeddingGemma and 3,877,571,133 bytes for Qwen3. The standalone warm ranges overlap. The contextual path also runs a Qwen3 request to resolve the question before retrieval. [Answer samples and model residency](document-workspace-baseline/answer-latency.jsonl)

The prior API returns HTTP 422 for the history payload. Its fully specified standalone prompt is the comparable baseline for the contextual prompt. The first contextual prompt, “How often is it inspected?”, abstained in all ten warm trials and the cold trial. The measured prompt, “What is its inspection interval?”, preserved the source’s phrase and included prior turns identifying the RZK-907. The results describe those two prompt forms on this corpus. [Paraphrase samples](document-workspace-baseline/answer-paraphrase-latency.jsonl)

## Automated checks

- The focused HTTP run passed 161 tests. Two opt-in preview cases ran in the full isolated suite. The full rerun passed 317 backend tests with deprecation warnings treated as errors. Six existing indexing timing cases were deselected.
- The first isolated run exposed a preview assertion that still expected HTTP 503 after deleting the saved object from MinIO. The current source contract returns HTTP 404 for that missing original. The corrected assertion passed in the 41-test preview run and the full backend rerun.
- Alembic reported no pending schema changes. Ruff lint and format checks passed.
- All 59 frontend tests passed. Oxlint, TypeScript, and the production Vite build passed.

## Rerun the checks

Use the workspace revision `b41e53f` for the browser selectors in these historical checks. Use the [current workspace check](release-verification.md#browser-checks) for the later UI.

Start the [isolated retrieval stack](retrieval-verification.md#start-the-isolated-stack). Apply Alembic and start the API, extraction worker, and index worker. Point Vite at the API with `VITE_API_PROXY_TARGET`. The examples use API port 18088 and frontend port 13072.

From `backend/`, run the Chrome checks with a new output filename each time.

```powershell
uv run --locked --with playwright==1.65.2 python -m verification.check_workspace_browser browser.jsonl
uv run --locked --with playwright==1.65.2 python -m verification.check_workspace_browser recovery.jsonl --recovery-only
uv run --locked --with playwright==1.65.2 python -m verification.check_workspace_browser trust.jsonl --trust-only
```

For a speech sample, start Narrator, use the browser script with `--headed`, and read its speech recap after a status change. [Narrator speech recap](https://support.microsoft.com/en-us/accessibility/windows/narrator/chapter-2-narrator-basics)

Stop the dedicated index worker and keep the extraction worker running. Pass the API stack’s environment file to the index recovery check. The check starts both test workers in sequence.

```powershell
uv run --locked --env-file ../retrieval.env --with playwright==1.65.2 python -m verification.check_workspace_browser index-recovery.jsonl --index-recovery-only
```

To compare answer latency, start the prior API on port 18089 and the current API on port 18090 against the same copied archive. Use the [original fixture manifest](retrieval-baseline/manifest.json). Stop both workers and keep other Ollama requests idle while the timer runs.

```powershell
uv run --locked --env-file ../retrieval.env python -m verification.measure_workspace_answers ../docs/retrieval-baseline/manifest.json answer-latency.jsonl --ollama http://127.0.0.1:11445
```

Use the Ollama origin configured for both APIs. Add `--paraphrased-follow-up` to repeat the earlier abstention case.

For the status-request comparison, start both workers on the copied archive after the answer timing. Start Vite from each checkout, with the prior frontend on port 13073 and the current frontend on port 13074. Point each frontend at its corresponding API.

```powershell
uv run --locked --with playwright==1.65.2 python -m verification.check_workspace_browser readiness.jsonl --origin http://127.0.0.1:13074 --prior-origin http://127.0.0.1:13073
```

Run these checks from `backend/` against the dedicated test stack. See [the indexing test setup](indexing-verification.md#start-an-isolated-stack) for the prior checkouts and outage controls.

```powershell
$env:DOCUMENTS_RUN_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_CLI_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_SCHEMA_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_WORKER_INTEGRATION = '1'
$env:DOCUMENTS_RUN_RETRIEVAL_INTEGRATION = '1'
$env:DOCUMENTS_RUN_INDEX_END_TO_END = '1'
$env:OLLAMA_RUN_EMBEDDING_SMOKE = '1'
uv run --locked --env-file ../integration.env pytest -q -W error::DeprecationWarning -k 'not test_indexing_baseline'
uv run --locked --env-file ../integration.env alembic check
uv run --locked ruff check
uv run --locked ruff format --check
```

Run these checks from `frontend/`.

```powershell
bun run lint
bun run typecheck
bun run test --run
bun run build
```

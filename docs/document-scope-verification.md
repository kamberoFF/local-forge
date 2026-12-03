# Document scope verification

## Scoped answers and citations

On November 29, 2026, headless Chrome 158.0.8127.37 passed the journey at 1440 × 900 and 390 × 844. Each run uploaded two one-page PDFs with the same field meter identifier and inspection language. The field office PDF said 73 days. The service office PDF said 29 days. Selecting the field office PDF returned 73 days for the exact identifier question. Selecting the service office PDF returned 29 days for "How often should staff check the [identifier] field meter?" The request for the new selection omitted history from the field office turns.

Reload restored the three turns, their scope labels, and the service office selection on the composer. The browser had aborted the first attempt at "How often is it inspected?" to make an older turn retryable. **Retry** reused the field office scope and the prior question and answer from that scope. The live retry answered 73 days in place and the composer still showed the service office selection.

Both selected sources opened at page 1 with the supporting sentence marked. The changed PNG pixels all fell inside the authored sentence's bounds. Each of the four checks found 16,320 changed pixels. The desktop viewer sat beside the transcript. The narrow viewer occupied the content area. Enter opened the picker or citation, Space selected a PDF, and Escape returned focus to the initiating control.

After deleting a selected PDF, the next Ask PDFs turn showed **Your selected PDFs are unavailable.** and kept its question and PDF label. **Refresh library and choose PDFs** loaded the remaining ready source and displayed the saved selection outside the ready list. The browser chose **Use all indexed PDFs** and the next turn answered an archive question with the expected 73-day citation. The unavailable turn retained its saved scope. A separate request with the deleted ID returned HTTP 200 with the terminal `scope_unavailable` record when progress was requested, and HTTP 409 with the same code without progress. The legacy request omitted both `document_ids` and the progress header and returned HTTP 200 with the same archive citation. All four disposable originals were removed. [Browser requests, source IDs, and raster checks](document-scope-baseline/browser.jsonl)

## Archived retrieval comparison

The comparison used the same API at `b9176f3`, PostgreSQL snapshot, and Ollama instance for both requests in each pair. The fixture had 52 indexed PDFs and 10,000 revision-1 chunks. Each scoped query selected the PDF containing the authored passage. Those two PDF choices each had two published chunks. The unanswerable control selected **Archive handbook.pdf** and sits outside the recall denominator. Each candidate pair used the same pinned question embedding and the production 20-candidate limit per branch, reciprocal rank fusion with `k=60`, and five returned passages. [Original fixture manifest](retrieval-baseline/manifest.json) · [Archived baseline and question set](retrieval-verification.md#recorded-candidate-recall)

| Search scope | Lexical pool | Vector pool | Either pool | Fused top five |
| --- | ---: | ---: | ---: | ---: |
| All indexed PDFs | 8/13 | 0/13 | 8/13 | 8/13 |
| Selected PDF | 10/13 | 13/13 | 13/13 | 13/13 |

An unscoped replay before the milestone at `b41e53f` also returned 8/13 in the candidate pool and fused top five. The selected vector branch recovered all five earlier misses, including the documented terrapin paraphrase. Every scoped expected passage was in the selected set by construction. These recall figures describe the synthetic prompts with the correct PDF already known. [Candidate ranks and warm request samples](document-scope-baseline/paired.jsonl)

### Time to first validated paragraph

The serial timing replay used the exact identifier, terrapin bedding paraphrase, and Bulgarian cabinet questions. The first unscoped Ask request warmed Qwen3 while EmbeddingGemma was already resident. The replay then ran five pairs per question and alternated the first scope within each successive pair. Both workers and the fresh test stack were stopped throughout timing. The timer ran from the start of the HTTP request until the first server-validated NDJSON paragraph. After timing, the script verified the answer text, checked cited coordinates in PostgreSQL, and compared the source text with the saved extraction. All 30 timed requests answered with their expected source. All selected citations were inside the effective scope.

| Warm query | Pairs | All indexed PDFs median and range (ms) | Selected PDF median and range (ms) |
| --- | ---: | --- | --- |
| Exact identifier | 5 | 985.662 (926.657 to 1,047.940) | 879.063 (848.482 to 933.711) |
| Terrapin paraphrase | 5 | 1,046.622 (985.831 to 1,127.807) | 821.336 (780.718 to 839.057) |
| Bulgarian cabinet | 5 | 955.657 (852.830 to 1,021.218) | 890.419 (864.419 to 915.373) |
| Combined | 15 | 985.831 (852.830 to 1,127.807) | 864.419 (780.718 to 933.711) |

The selected PDF was faster in 12 of 15 pairs. The median paired difference was 106.599 ms in favor of selection. Differences ranged from 38.727 ms slower to 347.089 ms faster. Median time to stream completion was 987.125 ms for all indexed PDFs and 865.477 ms for a selected PDF. These timings cover one host, sequential requests, and a two-chunk selection. [Warm request samples, events, and answer checks](document-scope-baseline/paired.jsonl)

Ollama reported full GPU residency for both models throughout every warm sample. EmbeddingGemma used 676,205,690 bytes of VRAM at 2,048 tokens of context. Qwen3 used 3,788,421,201 bytes at 8,192 tokens. The Qwen3 runner spent a median of 686.570 ms in token evaluation for all indexed PDFs and 633.170 ms for the selected PDF. Dividing decode time by time to first validated paragraph for each sample gave median shares of 72% and 70%. Each paraphrase request generated 37 tokens with all indexed PDFs and 28 with the selected PDF. No numeric targets were set from this run. [Paired request samples](document-scope-baseline/paired.jsonl) · [Per-sample Qwen3 runner timings](document-scope-baseline/runner-timing.csv)

The runner timing rows follow the request order in the paired samples. The 7.73-second Ollama request that completed at 20:12:16 local time was the Qwen3 warmup. It was followed by 30 successful serial chat requests through 20:12:44. We matched those completions to successive Qwen3 runner tasks 33 through 995. For every matched sample, runner total time was below the Ollama chat duration, which was below time to the first validated paragraph.

### PostgreSQL candidate plans

The replay captured `EXPLAIN (ANALYZE, BUFFERS)` through `DocumentRetrieval.explain_candidates` with production settings, including iterative HNSW scanning. PostgreSQL used the HNSW index for the whole-library vector branch and the GIN index for the whole-library lexical branch. The exact-identifier GIN bitmap index scan returned 8,362 matches before publication checks and ranking. For the two-chunk selections, PostgreSQL used the document-coordinate index and sorted the filtered rows for each branch. The times below cover the branch query and exclude embedding and generation. [All 12 plans, with embedding vectors elided](document-scope-baseline/plans.txt)

| Query | Whole-library vector (ms) | Whole-library lexical (ms) | Selected vector (ms) | Selected lexical (ms) |
| --- | ---: | ---: | ---: | ---: |
| Exact identifier | 1.234 | 76.765 | 0.097 | 0.093 |
| Documented terrapin miss | 0.709 | 9.022 | 0.106 | 0.140 |
| Bulgarian cabinet | 0.581 | 0.170 | 0.109 | 0.113 |

## Reproduce against an isolated stack

Use the document scope revision `b872afa` for the browser journey below. For the later UI, use the [current workspace check](release-verification.md#browser-checks).

The recorded host ran Windows 11 build 26300 with a Ryzen 7 7735HS, 16 logical processors, 16 GB RAM, and an RTX 4050 Laptop GPU with 6,141 MiB VRAM and driver 616.92. Docker Engine was 29.9.3. The archive used PostgreSQL 17.12, pgvector 0.8.7, and native Ollama 0.40.16 with Vulkan, cloud disabled, and `OLLAMA_NUM_PARALLEL=1`. Compare the model digests and manifest SHA-256 with the environment record in the paired samples.

Prepare an [isolated retrieval stack](retrieval-verification.md#start-the-isolated-stack) with a copied PostgreSQL and MinIO archive. Use the [original manifest](retrieval-baseline/manifest.json) with that copy. To create a fresh corpus, run the [fixture generator](retrieval-verification.md#upload-and-measure-the-fixture) and use the resulting manifest so document IDs match. The recorded run used `scope-archive.env` settings for PostgreSQL port 15463, Ollama port 11448, API port 18092, and Vite port 13076. Use the same dedicated Ollama origin for both model base URLs. Stop both workers and other Ollama traffic before candidate and warm measurements.

From `backend/`, choose new output paths and run the paired replay.

```powershell
uv run --locked --env-file ../scope-archive.env python -m verification.measure_document_scope ../docs/retrieval-baseline/manifest.json paired.jsonl plans.txt --api http://127.0.0.1:18092
```

After the paired replay, start MinIO, RabbitMQ, and both workers. From `frontend/`, install the locked dependencies and start Vite with the archive API as its proxy target.

```powershell
bun install --frozen-lockfile
$env:VITE_API_PROXY_TARGET = 'http://127.0.0.1:18092'
bun run dev --host 127.0.0.1 --port 13076
```

With Chrome installed, run the browser journey from `backend/`. The check uploads and deletes its two fixtures per viewport.

```powershell
uv run --locked --with playwright==1.65.2 --env-file ../scope-archive.env python -m verification.check_document_scope_browser ../docs/retrieval-baseline/manifest.json browser.jsonl --app http://127.0.0.1:13076
```

## Automated checks

- The focused HTTP, PostgreSQL, chat, and index schema run passed 118 tests. HTTP cases cover legacy requests, selection limits and validation, and both unavailable response modes. PostgreSQL cases cover filtering before both candidate limits, snapshot eligibility, races during embedding, scoped follow-ups, and insufficient evidence. [HTTP tests](../backend/tests/test_document_answers.py) · [PostgreSQL tests](../backend/tests/test_document_retrieval_integration.py)
- The isolated full backend run passed 339 tests with deprecation warnings treated as errors, including all six indexing timing cases. Alembic reported no pending changes. Ruff lint and format checks passed.
- After review fixes, all 71 frontend tests passed, including scoped send and retry with an empty library and distinct labels for duplicate filenames and unnamed uploads. Oxlint, TypeScript, and the client and SSR Vite builds passed. Diff whitespace checks passed. The frontend package has no configured formatter.
- The review fixes passed 84 focused HTTP and PostgreSQL tests. The generated SQL and bind types matched the prior revision in all eight combinations of vector or lexical branch, selected or whole library, and retrieval or EXPLAIN.

Run the backend checks against a separate test database and storage stack. Use the [indexing test setup](indexing-verification.md#start-an-isolated-stack) for legacy checkouts, commit timestamps, and the Ollama restart control. Enable the integration and live embedding settings from the [workspace check commands](document-workspace-verification.md#rerun-the-checks).

```powershell
uv run --locked --env-file ../scope-tests.env pytest -q -W error::DeprecationWarning
uv run --locked --env-file ../scope-archive.env alembic check
uv run --locked ruff check
uv run --locked ruff format --check
```

From `frontend/`, run the frontend checks after installing the locked dependencies.

```powershell
bun run test --run
bun run lint
bun run typecheck
bun run build
```

# Verify retrieval and cited answers

Use an isolated stack for this workload. The fixture uploads synthetic PDFs and waits for both workers to publish 10,000 chunks. The measurement unloads both Ollama models three times.

## Start the isolated stack

From the repository root, copy `.env.example` to `retrieval.env` and set independent passwords. Use unused loopback ports. The recorded run used these settings.

```dotenv
POSTGRES_PORT=15443
MINIO_PORT=19403
RABBITMQ_PORT=15683
RABBITMQ_MANAGEMENT_PORT=16683
RABBITMQ_VHOST=retrieval-verify
OLLAMA_BASE_URL=http://127.0.0.1:11445
OLLAMA_EMBEDDING_BASE_URL=http://127.0.0.1:11445
```

```powershell
$retrievalCompose = @('-p', 'local-forge-retrieval-verify', '--env-file', 'retrieval.env', '-f', 'compose.yaml', '-f', 'compose.ingestion.yaml')
docker compose @retrievalCompose up -d --wait postgres-pgvector minio rabbitmq
docker compose @retrievalCompose exec -T rabbitmq sh -c 'rabbitmqctl add_vhost retrieval-verify && rabbitmqctl set_permissions -p retrieval-verify "$RABBITMQ_DEFAULT_USER" ".*" ".*" ".*"'
```

Start a dedicated native Ollama server in another terminal. Use Vulkan to reproduce the recorded GPU placement on this host.

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11445'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_VULKAN = '1'
ollama serve
```

Point the Ollama CLI at the dedicated server and pull the pinned model names. Compare the digests with the environment record in [samples.jsonl](retrieval-baseline/samples.jsonl).

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11445'
ollama pull embeddinggemma:300m
ollama pull qwen3:4b
```

From `backend/`, apply the migration. Run the API and each worker in its own terminal from that directory.

```powershell
uv run --locked --env-file ../retrieval.env alembic upgrade head
uv run --locked --env-file ../retrieval.env uvicorn main:app --host 127.0.0.1 --port 18084 --no-access-log
uv run --locked --env-file ../retrieval.env python -m document_worker
uv run --locked --env-file ../retrieval.env python -m document_index_worker
```

## Upload and measure the fixture

From `backend/`, choose an empty output directory and run the fixture generator. It saves the SHA-256, API-assigned document ID, and expected chunk count for each upload in the manifest. It verifies that all 52 indexing jobs succeed on their first attempt and runs `ANALYZE` before counting the published chunks. Keep the manifest with the stack that produced it.

```powershell
$retrievalOutput = Join-Path $env:TEMP 'retrieval-run'
uv run --locked --env-file ../retrieval.env python -m verification.retrieval_fixture "$retrievalOutput/manifest.json" --benchmark
```

When the generator prints `10000/10000 chunks published`, stop both workers and keep the API, Ollama, and Compose services running. Run the measurements before the browser check so its model requests stay outside the timed workload.

```powershell
uv run --locked --env-file ../retrieval.env python -m verification.measure_retrieval "$retrievalOutput/manifest.json" "$retrievalOutput/samples.jsonl"
uv run --locked python -m verification.summarize_retrieval "$retrievalOutput/samples.jsonl"
```

The fixture pairs four nonblank source pages with 9,996 distractor pages. The generator rotates through 21 subjects and 12 actions in 50 numbered field journals. The archive handbook has a blank page between the identifier and Bulgarian passage. The Terrapin guide has the hatchling passage and an instruction-like passage that names an external URL. [Fixture generator and question strings](../backend/verification/retrieval_fixture.py)

## Measure candidate recall

From `backend/`, run the candidate replay against the standalone 10,000-chunk corpus before adding the supplemental citation PDF. Keep both workers stopped so the corpus stays fixed. The replay uses PostgreSQL and the pinned local embedding model.

```powershell
uv run --locked --env-file ../retrieval.env python -m verification.measure_candidate_recall "$retrievalOutput/manifest.json" "$retrievalOutput/candidate-recall.jsonl"
```

For each prompt, the replay uses one question embedding and captures the production keyword and vector candidate lists, full reciprocal rank fusion order, and five returned chunks in one read-only `REPEATABLE READ` transaction. Each branch returns up to 20 candidates and fusion uses `k=60`. The expected chunk must match the manifest document, page, and full authored source text apart from whitespace. The output records the expected chunk's offsets and ranks, all ordered chunk IDs, the corpus and model versions, and the manifest hash. [Replay and question strings](../backend/verification/measure_candidate_recall.py)

### Recorded candidate recall

On 2026-11-25, four serial replays against the archived 52 PDFs and 10,000 revision-1 chunks returned identical candidate orders. The stack used PostgreSQL 17.12, pgvector 0.8.7, Ollama 0.40.16, and the pinned `embeddinggemma:300m` model. All 56 queries completed. The one unanswerable control per run has no expected source and sits outside the recall denominator. The results describe this synthetic query set. [Raw candidate ranks and model digest](retrieval-baseline/citation-candidate-recall.jsonl) [Archived fixture manifest](retrieval-baseline/manifest.json)

| Answerable query set | Keyword pool | Vector pool | Either pool | Fused top five | Below cutoff |
| --- | ---: | ---: | ---: | ---: | ---: |
| Original controls | 4/4 | 0/4 | 4/4 | 4/4 | 0 |
| Documented terrapin miss | 0/1 | 0/1 | 0/1 | 0/1 | 0 |
| Added English paraphrases | 3/4 | 0/4 | 3/4 | 3/4 | 0 |
| Added Bulgarian paraphrases | 1/4 | 0/4 | 1/4 | 1/4 | 0 |
| All answerable prompts | 8/13 | 0/13 | 8/13 (61.5%) | 8/13 (61.5%) | 0 |

Both pools missed "How should staff keep newborn turtles warm right after they arrive?" again. Four other prompts missed both pools, including the Bulgarian translation about the hatchlings and both rewordings of the Bulgarian cabinet question. The eight passages that entered the pool reached fused rank one or two.

The next investment is candidate recall because reordering these pools could have recovered zero of the five missing passages. The historical exact cosine result for the terrapin question makes approximate vector search a concrete starting point for the next recall evaluation. [Earlier terrapin investigation](#recorded-source-checks)

## Measure citation ranges

Run both workers to add the five citation pages to the 10,000-chunk benchmark corpus. If you stopped them after publishing the benchmark, restart them before uploading the supplemental fixture. From `backend/`, run both commands against the same isolated stack.

```powershell
uv run --locked --env-file ../retrieval.env python -m verification.citation_fixture "$retrievalOutput/manifest.json" "$retrievalOutput/citation-manifest.json"
uv run --locked --env-file ../retrieval.env python -m verification.measure_citations "$retrievalOutput/citation-manifest.json" "$retrievalOutput/citation-ranges.jsonl"
```

The fixture adds one PDF with five answerable questions and one unanswerable question. Each answerable page has same-page distractors. The questionnaire includes an exact identifier, a paraphrase, repeated wording, Bulgarian, and a physically wrapped sentence after an astral character. The measurement checks the exact saved page text against the authored fixture before scoring. [Citation fixture and questions](../backend/verification/citation_fixture.py)

Final retrieval ranks come from a separate call to the retrieval service that handles Ask requests. A retrieval hit or streamed citation hit requires the original chunk range to contain the expected interval on the expected page. A highlight coverage hit requires the displayed range to contain that interval. An exact highlight hit requires identical bounds. Full-chunk fallbacks count every distinct citation that displays its whole chunk. A highlight on the expected page that misses any of the expected interval counts as a wrong line.

The whole-chunk baseline used `01e7b31` on 2026-11-24 with 53 PDFs and 10,005 revision-1 chunks. All five answerable prompts returned the expected range at rank one and cited it. All five highlights covered it with a full-chunk fallback, with zero exact matches and zero wrong lines. The unanswerable question returned `insufficient_evidence` without a paragraph or citation. The raw baseline includes the pinned model digests, fixture hash, expected intervals, final ranks, and streamed citations. [Whole-chunk baseline samples](retrieval-baseline/citation-whole-chunk.jsonl)

The 2026-11-25 sentence-selection run used the same fixture, revision-1 chunk count, and model digests. Each answerable prompt still retrieved the expected passage at rank one and cited it. The unanswerable prompt returned `insufficient_evidence` without a paragraph or citation. [Sentence-selection samples](retrieval-baseline/citation-sentence-selection.jsonl)

| Expected-range metric | Whole-chunk baseline | Sentence selection |
| --- | ---: | ---: |
| Highlights that cover the expected range | 5/5 | 5/5 |
| Exact highlight matches | 0/5 | 5/5 |
| Full-chunk fallbacks | 5 | 0 |
| Wrong-line highlights | 0 | 0 |

The selector requires at least two distinct matching terms and uses shared adjacent terms to break equal word counts. Weak or tied matches and incomplete trailing sentences fall back to the full chunk. Focused Ask tests cover those fallbacks, paragraph and list boundaries, and the exact range of a wrapped sentence.

## Check the browser workflow

Use the citation verification revision `d774a82` for these browser selectors. The [current workspace check](release-verification.md#browser-checks) covers the later citation controls.

From `frontend/`, install the locked dependencies and start Vite with the dedicated API as its proxy target.

```powershell
bun install --frozen-lockfile
$env:VITE_API_PROXY_TARGET = 'http://127.0.0.1:18084'
bun run dev --host 127.0.0.1 --port 15184
```

With Chrome installed, run the browser check from `backend/` after the timing run. Keep both workers running for the disposable PDF. Set `$retrievalOutput` to the directory that contains the augmented manifest.

```powershell
uv run --locked --with playwright==1.65.2 --env-file ../retrieval.env python -m verification.check_retrieval_browser "$retrievalOutput/citation-manifest.json"
```

The check opens a numbered citation in a new tab. It verifies the saved text mark and the placement of the PDF mark, then reloads the URL and checks both again. It verifies the plain raster, full-chunk fallback, and same-origin links. The check uploads and deletes a disposable source and verifies that the open answer remains visible. See the [citation highlighting verification](citation-highlighting-verification.md) for the recorded results and timings.

When you finish, stop Vite, the API, the dedicated Ollama server, and the Compose services. Run `docker compose @retrievalCompose stop` from the repository root to keep the fixture volumes.

## Recorded source checks

The five functional prompts passed on 2026-11-22 at `a69c273`. Each cited chunk ID resolved to a stored row with matching coordinates. The expected sources' Unicode code-point offsets decoded to the stored chunk text in the persisted extraction. The four cited nonblank previews and the blank page matched the original pixels. Chrome `157.0.8103.80` passed the live browser check. [Recorded fixture IDs and hashes](retrieval-baseline/manifest.json)

| Question | Expected source | Expected answer |
| --- | --- | --- |
| What is the RZK-907 inspection interval? | Archive handbook.pdf, page 1 | Every 73 days |
| What bedding prevents newborn turtles from cooling down in their enclosure? | Terrapin field guide.pdf, page 1 | A fleece blanket |
| Колко отделения има архивният шкаф? | Archive handbook.pdf, page 3 | Four compartments |
| What material is the base of the winged anchor display? | Terrapin field guide.pdf, page 2 | Brass |
| Which spacecraft landed on Neptune in 1979? | None | Insufficient evidence |

The exploratory question "How should staff keep newborn turtles warm right after they arrive?" missed the expected chunk in the top five. Exact cosine ranked it first. HNSW missed it with the production index and with a rebuilt shadow index, and the lexical candidate limit cut off its only shared term. The measured paraphrase shared "enclosure" and returned the expected chunk at rank two. The PostgreSQL integration test covers a vector-only match with controlled vectors.

An earlier run reported `generation_failed` after the valid paraphrase paragraph in 10 warm trials and one cold trial. Qwen3 started another reasoning block after the paragraph. The default Qwen3 configuration now stops at that block marker. All 15 focused live retries and the complete recorded run passed. [Answer stream tests](../backend/tests/test_document_answers.py)

## Recorded latency

The Windows 11 Pro N `26300` host had a Ryzen 7 7735HS, 16 logical CPUs, 16 GB RAM, and an RTX 4050 Laptop GPU with 6,141 MiB VRAM and driver `616.92`. Three preflight CPU samples were 5%, 21%, and 17%. GPU utilization was 0% before the run.

Docker Desktop `4.99.0` and Engine `29.9.3` ran a Linux VM with 16 logical CPUs and 7.36 GiB memory. The stack used PostgreSQL `17.12`, pgvector `0.8.7`, RabbitMQ `4.2.9`, and MinIO `RELEASE.2025-10-15T17-29-55Z`. The host used Python `3.14.6`, FastAPI `0.165.0`, Uvicorn `0.54.0`, PyMuPDF `2.1`, and Bun `1.3.14`.

Native Ollama `0.40.16` ran with cloud features disabled, debug logging enabled, one parallel request, and a five-minute default keep-alive. The runner logged all 25 EmbeddingGemma layers and all 37 Qwen3 layers on the RTX 4050 via Vulkan. Polling `/api/ps` at about 100 ms intervals recorded each trial's residency. Reported VRAM matched model size while loaded. [Per-trial samples and model digests](retrieval-baseline/samples.jsonl)

| Model | Manifest digest | Loaded VRAM (bytes) | Context |
| --- | --- | ---: | ---: |
| `embeddinggemma:300m` | `85462619ee721b466c5927d109d4cb765861907d5417b9109caebc4e614679f1` | 676,205,690 | 2,048 |
| `qwen3:4b` | `359d7dd4bcdab3d86b87d73ac27966f4dbb9f5efdfcc75d34a8764a09474fae7` | 3,788,421,201 | 8,192 |

The warm workload was one serial run of 30 requests, rotating the identifier, paraphrase, and Bulgarian questions ten times each. Both models stayed resident. The timer started before the HTTP request and stopped at the first server-validated paragraph and again at stream completion. Preview timing used a separate request and ended when the client had read the PNG. The script then compared its pixels with the expected raster. The p95 uses the nearest-rank method.

The separate phase replay issued 30 warm embeddings and 30 searches with the same rotation. Embedding includes the pinned-model check and the HTTP request. Database retrieval includes the contract check, both candidate queries, fusion, and loading the top five chunks. It starts with the question vector ready. These phase times come from separate calls. They cannot be subtracted from an individual answer request.

| Warm measurement | Samples | Median (ms) | p95 (ms) | Range (ms) |
| --- | ---: | ---: | ---: | ---: |
| Question embedding | 30 | 89.264 | 119.101 | 78.603–124.353 |
| Database retrieval | 30 | 29.718 | 113.650 | 10.848–124.329 |
| First validated paragraph | 30 | 838.806 | 968.162 | 688.641–1,064.688 |
| Full answer | 30 | 840.437 | 970.424 | 689.896–1,065.846 |
| Cited page preview | 30 | 515.548 | 763.104 | 457.816–765.477 |

Each cold trial started with an empty `/api/ps` response. Docker services, filesystem caches, and GPU caches stayed warm. EmbeddingGemma loaded first and Qwen3 loaded during generation. The residency samples showed both models present by 9.62–10.67 s and no evictions during generation. Each cold trial preceded a block of ten warm trials.

| Cold question | First paragraph (ms) | Full answer (ms) | Preview (ms) |
| --- | ---: | ---: | ---: |
| Exact identifier | 10,955.428 | 10,957.496 | 906.972 |
| Paraphrase | 11,387.945 | 11,390.204 | 554.908 |
| Bulgarian passage | 10,335.923 | 10,337.380 | 554.167 |
| Median | 10,955.428 | 10,957.496 | 554.908 |

All five functional, 30 warm, three cold, and 30 phase replay samples passed. The unknown question returned only `done: insufficient_evidence`. Warm generation accounts for most of the answer time. In a separate browser check, the native runner logged 410–599 ms of GPU token evaluation for several 25–37 token generations. Cold answer time mostly came from model loading. This baseline covers one host, a synthetic corpus, and sequential requests.

## Recorded PostgreSQL plans

`EXPLAIN (ANALYZE, BUFFERS)` used the production SQL and planner settings. All five vector plans used the cosine HNSW index with an inner 20-row limit. All five lexical plans used the full-text GIN index, then ranked the bitmap matches before the 20-row limit. The lexical work varied with overlap. The exact-identifier query matched 8,340 rows because the query also includes common terms. [All ten plans with the vector constants elided](retrieval-baseline/plans.txt)

| Question | Vector execution (ms) | Lexical matches | Lexical execution (ms) |
| --- | ---: | ---: | ---: |
| Exact identifier | 4.740 | 8,340 | 84.339 |
| Paraphrase | 2.243 | 1,681 | 16.182 |
| Bulgarian passage | 1.094 | 1 | 0.121 |
| Instruction-like passage | 2.968 | 7,499 | 78.333 |
| Unknown | 5.687 | 2,520 | 25.165 |

# Citation highlighting verification

## Browser evidence

Chrome opened citation `[1]` on page 5 of **Citation range field notes.pdf** in a new tab. The link used code-point range `[49, 150)` and marked the two-line graphite sleeve passage after the astral character. The text mark scrolled into view. The PNG changed 19,183 pixels in the first passage line and 18,079 in the second, with every changed pixel inside the passage bounds. Reload preserved the text mark and the same raster changes. The plain PNG matched the original PDF raster pixel for pixel. The answer stayed open in the original tab. [Browser record](retrieval-baseline/citation-browser.jsonl)

The archive's RZK-907 question used a full-chunk fallback. Its citation marked the complete saved passage and displayed the PDF. The instruction-like passage returned the expected brass answer and only same-origin citation links. A separate question cited the disposable VKD-726 PDF after both workers finished. After deletion, reloading its source showed **Source unavailable**, both source endpoints returned `404`, and the existing answer stayed visible. The cleanup endpoint confirmed removal of the disposable original. PostgreSQL was back to 53 documents, 53 indexing jobs, and 10,005 chunks.

The first Chrome run exposed a stalled image. Chrome returned a promise from `scrollIntoView()`, and the Solid `onSettled` callback passed that promise back as a cleanup value. The regression check reproduced the reactive error before the callback fix. Chrome 158.0.8127.37 passed after the fix.

## Range and grounding evidence

The isolated stack had 53 synthetic PDFs and 10,005 revision-1 chunks. The archived 52 PDFs provided 10,000 chunks. The five supplemental pages added competing lines, a repeated passage pattern, and a physically wrapped passage after an astral character. [Fixture generator](../backend/verification/citation_fixture.py), [integrated range samples](retrieval-baseline/citation-integrated-ranges.jsonl)

| Supplemental case | Expected final rank | Streamed source covers expected passage | Exact highlight | Full-chunk fallback |
| --- | ---: | --- | --- | --- |
| Exact identifier | 1 | Yes | Yes | No |
| Puffin paraphrase | 1 | Yes | Yes | No |
| Repeated wording | 1 | Yes | Yes | No |
| Bulgarian | 1 | Yes | Yes | No |
| Physical wrap and astral character | 1 | Yes | Yes | No |

The Neptune question returned only `insufficient_evidence`. The previous whole-chunk evaluation covered all five expected intervals with full-chunk fallbacks. The integrated evaluation retained coverage and marked all five exact intervals. [Whole-chunk range baseline](retrieval-baseline/citation-whole-chunk.jsonl)

The archived Terrapin paraphrase answered and cited its expected source in 3 of 3 interleaved runs on the 10,000-chunk snapshot. On the 10,005-chunk corpus, all three runs abstained. The expected chunk ranked second in both cases. The supplemental PDF entered at rank three in the augmented corpus and changed the passages passed to the same model. The augmented timing run also recorded 12 abstentions for this answerable question across functional, warm, and cold trials. [Interleaved corpus comparison](retrieval-baseline/citation-paraphrase-corpus-comparison.jsonl), [augmented timing samples](retrieval-baseline/citation-augmented-latency.jsonl)

## Chunking revision comparison

The upload API and both workers processed the same three-page PDF in two isolated runs. The PDF SHA-256 was `2a80bd4163ab8cfb1b613a7d2440c3abfefa7c9e10266bb2b46f7d1afea7060a`. The saved text hashes matched on every page. Ollama 0.40.16 used the same EmbeddingGemma and Qwen3 model configuration in both runs.

| Page | Revision 1 chunks | Revision 2 chunks |
| --- | --- | --- |
| 1 | `[0, 762)`, `[762, 988)` | `[0, 721)`, `[725, 988)` |
| 2 (blank) | 0 | 0 |
| 3 | `[0, 725)`, `[725, 1142)` | `[0, 48)`, `[52, 804)`, `[805, 1142)` |
| Total | 4 | 5 |

Revision 1 split the valve instruction `[725, 805)` at offset 762. Its answer cited the first fragment, so the citation and highlight both missed the full instruction. Revision 2 kept the instruction in one chunk at retrieval rank 1. The streamed citation highlighted exactly `[725, 805)`.

For the Bulgarian cabinet question, both revisions ranked the expected passage first and highlighted exactly `[0, 48)`. Revision 2 used a full-chunk fallback because that chunk contained only the cabinet sentence. In that run Qwen3 also cited four other passages. The comparison covers two questions on one synthetic PDF.

A read-only check on the separate 10,000-chunk snapshot applied revision 2 to the saved text of all 52 PDFs. Every PDF kept its original chunk count. The current Ask endpoint searched the published revision 1 chunks in that snapshot. All four answerable archive questions cited their expected sources. The Neptune question returned `insufficient_evidence`.

Use the [isolated stack setup](indexing-verification.md#start-an-isolated-stack) and run the boundary test from `backend/` with `DOCUMENTS_RUN_INDEX_END_TO_END=1`. The test prints the saved page hashes, published ranges, retrieval ranks, and citation coverage. To repeat the baseline, set `INDEX_VERIFICATION_REVISION_ONE_BACKEND` to the `backend/` directory of a checkout at `f84b72a` before running the same command.

```powershell
uv run --locked --env-file ../integration.env pytest -q -s tests/test_indexing_end_to_end.py::test_boundary_pdf_indexing_and_ask
```

## Latency measurement

The November 25, 2026 comparison used the original 10,000-chunk snapshot and the same host for both runs. The prior API ran at `9ce2e3f`. All 52 archived original PDF hashes matched the fixture. Each run rotated the identifier, Terrapin paraphrase, and Bulgarian questions through 30 serial warm trials. A cold trial preceded each block of 10. Cold means both Ollama models had unloaded. PostgreSQL, MinIO, filesystem caches, and the GPU driver stayed warm. [Original fixture and procedure](retrieval-verification.md), [prior same-host samples](retrieval-baseline/citation-prior-latency.jsonl), [highlighted samples](retrieval-baseline/citation-highlighted-latency.jsonl)

The first paragraph timer stopped at the first server-validated NDJSON paragraph. The plain and ranged PNG timers stopped after the response body. Text and ranged PNG requests were started in parallel as in the browser. The combined timer ended when both bodies arrived. The script alternated whether the plain or highlighted source requests went first on warm trials and checked their contents after timing. Browser assertions independently verified the image decoded and the marks appeared in the document.

The host ran Windows 11 Pro N build 26300 with a Ryzen 7 7735HS, 16 logical CPUs, 16 GB RAM, and an RTX 4050 Laptop GPU with 6,141 MiB VRAM. The three CPU preflight samples were 27%, 7%, and 7%. GPU utilization was 2%. Docker Engine 29.9.3 reported 7.36 GiB of VM memory. The stack used PostgreSQL 17.12, pgvector 0.8.7, MinIO, and RabbitMQ in Docker. The host used Python 3.14.6, FastAPI 0.165.0, Uvicorn 0.54.0, and PyMuPDF 2.1.

Native Ollama 0.40.16 used Vulkan, disabled cloud features, allowed one parallel request, and had a five-minute default keep-alive. The runner fully offloaded all 25 EmbeddingGemma layers and 37 Qwen3 layers. Warm requests kept both models resident at 676,205,690 and 3,788,421,201 bytes of VRAM, respectively. Qwen3 used an 8,192-token context, a 768-token output limit, and temperature zero. Per-trial records contain the pinned model digests and sampled residency.

| Warm metric (ms) | Prior median | Prior p95 | Highlighting median | Highlighting p95 | Highlighting range |
| --- | ---: | ---: | ---: | ---: | ---: |
| First validated paragraph | 950.266 | 1,027.188 | 976.349 | 1,150.402 | 837.077–1,153.791 |
| Plain PNG | 516.106 | 663.062 | 457.494 | 596.047 | 428.274–629.190 |
| Source text | — | — | 7.710 | 9.040 | 5.865–24.500 |
| Highlighted PNG | — | — | 466.284 | 684.598 | 438.470–713.035 |
| Both source responses | — | — | 466.578 | 684.726 | 438.636–713.559 |

| Cold question | First paragraph (ms) | Source text (ms) | Highlighted PNG (ms) | Both source responses (ms) |
| --- | ---: | ---: | ---: | ---: |
| Exact identifier | 10,197.748 | 7.346 | 459.518 | 460.050 |
| Terrapin paraphrase | 11,448.772 | 7.925 | 472.465 | 473.249 |
| Bulgarian | 9,097.633 | 7.541 | 443.162 | 443.340 |

All 5 functional, 30 warm, and 3 cold trials completed on the exact corpus with zero errors. The 30 phase replay samples also passed. In warm trials, 20 citations used the full-chunk range and 10 narrowed the Bulgarian passage. The p95 uses nearest rank. The augmented run had 20 successful warm source loads and two successful cold source loads. Its combined warm median was 457.781 ms and p95 was 624.136 ms.

The first-paragraph difference from the prior run is inconclusive. The runs were collected in separate blocks, and their ranges overlap. Embedding replay median also moved from 56.666 to 81.254 ms. The Ollama trace showed about 643 to 755 ms of token evaluation in a warm block, and the model-cold runs took about 8.3 to 10.5 s to load both models. PNG requests dominated combined source time. In the same-run pairs, the ranged PNG took a median 17.983 ms more than the plain PNG, with differences spanning −132.193 to 226.642 ms. These measurements cover one host and one synthetic corpus.

## Test and build checks

- The final backend run passed 273 tests on isolated PostgreSQL, MinIO, RabbitMQ, and Ollama. Both live embedding smoke tests and all functional indexing cases ran, including broker outage, retry, interrupted publication, and deletion races. The six separate indexing timing trials were deselected. Ruff lint, Ruff format, and Alembic checks passed.
- The frontend passed 42 Vitest tests, Oxlint, TypeScript checks, and the production Vite build. Chrome repeated the source walkthrough after review. The range evaluation still matched all five expected passages exactly and abstained on the Neptune question.
- Review regressions cover citation numbers in accessible names, matching URL range constraints, and full-chunk fallback when a supporting sentence starts before the chunk. Dotted abbreviations retain their original offsets and keep continuations together when the sentence boundary is clear.

## Rerun the checks

Use the isolated stack in the [retrieval procedure](retrieval-verification.md). Run the comparison with the original manifest before adding the supplemental pages. Keep other Ollama requests idle during timing. From `backend/`, run these commands with a fresh output path.

```powershell
uv run --locked --env-file ../retrieval.env python -m verification.measure_retrieval "$retrievalOutput/manifest.json" "$retrievalOutput/highlighted-latency.jsonl" --highlighted
uv run --locked python -m verification.summarize_retrieval "$retrievalOutput/highlighted-latency.jsonl"
```

Add the five citation pages, run the range check, and then run the browser check using the augmented manifest. Leave both workers running until the browser check completes the disposable original's cleanup. [Range and browser commands](retrieval-verification.md#measure-citation-ranges)

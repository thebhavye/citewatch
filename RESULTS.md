# Results

FiscalQA Pro, regime R3, the official 209 scored questions. Same CGI text, same embedder (multilingual-e5-small), same generator (gemini-3.5-flash-lite, temperature 0), same 5 articles of context. Scored by the benchmark's own `scripts/score_nuggets.py`. Rerun everything with `make eval`.

| Condition | Strict accuracy | Nugget coverage | Gold version in context | Gold version first | Cost / question | Latency p50 | Latency p95 |
|---|---|---|---|---|---|---|---|
| No retrieval (the model alone) | 0.5% | 48.8% | – | 0.0% | $0.00029 | 0.73 s | 57.74 s |
| Vector RAG, today's text of every article | 0.5% | 47.4% | 0.0% | 0.0% | $0.00163 | 1.40 s | 3.61 s |
| Vector RAG, every version, no notion of time | 24.4% | 61.7% | 10.0% | 9.1% | $0.00168 | 1.41 s | 2.77 s |
| Vector RAG, versions in force on the question date (metadata filter) | 71.3% | 82.3% | 63.2% | 53.6% | $0.00157 | 1.74 s | 5.64 s |
| **Citewatch: SelfGraph on HydraDB, read as_of the question date** | 97.6% | 98.1% | 97.6% | 83.3% | $0.00172 | 3.43 s | 8.79 s |
| Upper bound: the gold version handed to the model | 99.5% | 99.8% | 100.0% | 100.0% | $0.00058 | 0.79 s | 57.74 s |

## Retrieval only (no LLM, free to rerun)

| Retriever | Gold version in the 5 articles | Gold version first | Latency p50 |
|---|---|---|---|
| vec_static | 0.0% | 0.0% | 0.10 s |
| vec_all | 10.1% | 9.1% | 0.11 s |
| vec_date | 63.2% | 53.6% | 0.10 s |
| graph | 97.6% | 83.2% | 1.11 s |

## Ablations of the graph retriever (retrieval only)

`params-off` is the headline configuration; the parameter index (`full`, `params-first`) is post hoc.

| Variant | Gold version in context | Gold version first |
|---|---|---|
| graph_full | 96.7% | 82.3% |
| graph_refs-off | 96.7% | 82.3% |
| graph_params-off | 97.6% | 83.2% |
| graph_params-off_refs-off | 97.6% | 83.2% |
| graph_params-first | 96.2% | 74.2% |

# Saved benchmark output

The output behind RESULTS.md, from the runs of 14 December 2026.

- `summary_<condition>.json`: accuracy, cost and latency for all 209 questions.
- `scored_<condition>.json`: the official scorer's result for each question.
- `responses_<condition>.json`: each answer, the versions retrieved, tokens, cost and latency.
- `retrieval_*.json`: retrieval-only scores and ablations. These reran on 15 December with the same accuracy.

The raw answers are included for the Citewatch graph and the three vector baselines. For `closed` (no retrieval) and
`oracle` (gold version given) only the per-question scores and summaries were kept.

A rerun on 15 December of the LLM conditions stopped at the Gemini API quota, so the answer scores are from the
14 December run. `make eval` asks the model for every answer that is not already saved in `work/`.

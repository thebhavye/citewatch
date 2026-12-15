"""Write RESULTS.md from the files `make eval` produced: one table, every number traceable to a work/ file.

    python results.py      -> RESULTS.md (project root)
"""
from __future__ import annotations

import json

from common import GEN_MODEL, WORK

ROOT = WORK.parent
CONDS = [("closed", "No retrieval (the model alone)"),
         ("vec_static", "Vector RAG, today's text of every article"),
         ("vec_all", "Vector RAG, every version, no notion of time"),
         ("vec_date", "Vector RAG, versions in force on the question date (metadata filter)"),
         ("graph", "**Citewatch: SelfGraph on HydraDB, read as_of the question date**"),
         ("oracle", "Upper bound: the gold version handed to the model")]
# built after reading the graph's misses, so never part of the headline table
POSTHOC = [("graph_params", "Citewatch + parameter index (post hoc: built after reading the misses)")]


def load(name: str) -> dict | None:
    p = WORK / name
    return json.load(open(p, encoding="utf-8")) if p.exists() else None


def main():
    lines = ["# Results", "",
             f"FiscalQA Pro, regime R3, the official 209 scored questions. Same CGI text, same embedder "
             f"(multilingual-e5-small), same generator ({GEN_MODEL}, temperature 0), same 5 articles of context. "
             "Scored by the benchmark's own `scripts/score_nuggets.py`. Rerun everything with `make eval`.", "",
             "| Condition | Strict accuracy | Nugget coverage | Gold version in context | Gold version first | Cost / question | Latency p50 | Latency p95 |",
             "|---|---|---|---|---|---|---|---|"]
    for c, label in CONDS:
        s = load(f"summary_{c}.json")
        if not s:
            lines.append(f"| {label} | not run | | | | | | |")
            continue
        g = s.get("gold_version_in_context")
        lines.append(f"| {label} | {s['strict']:.1%} | {s['coverage']:.1%} | {'–' if g is None else f'{g:.1%}'} | "
                     f"{s['gold_version_top1']:.1%} | ${s['cost_per_q_usd']:.5f} | {s['latency_p50_s']:.2f} s | "
                     f"{s['latency_p95_s']:.2f} s |")
    post = [(c, label, load(f"summary_{c}.json")) for c, label in POSTHOC]
    if any(s for _, _, s in post):
        lines += ["", "## Post hoc (not the headline)", "",
                  "Changes made after looking at the headline run's misses. Reported apart, since a score on the same",
                  "questions that guided the change is optimistic.", "",
                  "| Condition | Strict accuracy | Nugget coverage | Gold version in context | Cost / question | Latency p50 |",
                  "|---|---|---|---|---|---|"]
        for c, label, s in post:
            if s:
                lines.append(f"| {label} | {s['strict']:.1%} | {s['coverage']:.1%} | {s['gold_version_in_context']:.1%} | "
                             f"${s['cost_per_q_usd']:.5f} | {s['latency_p50_s']:.2f} s |")
    r = load("retrieval_summary.json")
    if r:
        lines += ["", "## Retrieval only (no LLM, free to rerun)", "",
                  "| Retriever | Gold version in the 5 articles | Gold version first | Latency p50 |", "|---|---|---|---|"]
        for c, s in r.items():
            lines.append(f"| {c} | {s['gold_version_in_context']:.1%} | {s['gold_version_top1']:.1%} | {s['latency_p50_s']:.2f} s |")
    v = load("retrieval_variants.json")
    if v:
        lines += ["", "## Ablations of the graph retriever (retrieval only)", "",
                  "`params-off` is the headline configuration; the parameter index (`full`, `params-first`) is post hoc.", "",
                  "| Variant | Gold version in context | Gold version first |", "|---|---|---|"]
        for c, s in v.items():
            lines.append(f"| {c} | {s['gold_version_in_context']:.1%} | {s['gold_version_top1']:.1%} |")
    (ROOT / "RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

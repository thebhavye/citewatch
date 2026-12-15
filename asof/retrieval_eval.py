"""Retrieval-only scores on the official 209 R3 questions: does each retriever put the gold *version* in the
context it hands the LLM, and first? No LLM is called, so this reruns for free and in minutes.

Same chunk index, same embedder, same k=5 articles for every condition. The question date comes from the
question text, never from gold labels.

Usage: python retrieval_eval.py [--limit N]     -> work/retrieval_<cond>.json, work/retrieval_summary.json
"""
from __future__ import annotations

import argparse
import json
import time

from common import WORK, load_questions, parse_question_date
from graph_retriever import GraphRetriever
from vector import VectorIndex

K = 5


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--variants", default="", help="graph ablations only, e.g. refs:off,params:off,params:first")
    args = ap.parse_args()
    qs = load_questions()[: args.limit or None]
    idx = VectorIndex()
    gr = GraphRetriever(index=idx, params="off")  # `graph`: the configuration scored before reading any miss
    conds = {
        "vec_static": lambda q, d: [h["version_id"] for h in idx.retrieve(q, "static", d, K)],
        "vec_all": lambda q, d: [h["version_id"] for h in idx.retrieve(q, "all", d, K)],
        "vec_date": lambda q, d: [h["version_id"] for h in idx.retrieve(q, "date", d, K)],
        "graph": lambda q, d: gr.retrieve(q, d, K),
    }
    if args.variants:  # each variant reuses the same graph connection with one switch changed
        if gr.pidx is None:  # the headline config does not load the parameter index; the variants need it
            from param_index import ParamIndex
            gr.pidx = ParamIndex()
        conds = {}
        for v in args.variants.split(","):
            def run(q, d, v=v):
                gr.follow_refs, gr.params_mode = "refs:off" not in v, "interleave"
                for part in v.split("+"):
                    if part.startswith("params:"):
                        gr.params_mode = part.split(":")[1]
                return gr.retrieve(q, d, K)
            conds["graph_" + v.replace(":", "-").replace("+", "_")] = run
    rows = {c: [] for c in conds}
    for i, q in enumerate(qs, 1):
        date, gold = parse_question_date(q["prompt"]), q["gold"]
        for c, fn in conds.items():
            t0 = time.perf_counter()
            out = fn(q["prompt"], date)
            path = out.get("path") if isinstance(out, dict) else None
            vids = out["versions"] if isinstance(out, dict) else out
            rows[c].append({"qid": q["qid"], "date": date, "gold_version_id": gold["version_id"],
                            "gold_article": gold["article_cid"], "retrieved": vids,
                            "gold_in_context": gold["version_id"] in vids,
                            "gold_top1": bool(vids) and vids[0] == gold["version_id"],
                            "seconds": round(time.perf_counter() - t0, 3), "path": path})
        if i % 10 == 0:
            print(f"{i}/{len(qs)}", flush=True)
    summary = {}
    for c, rs in rows.items():
        n = len(rs)
        secs = sorted(r["seconds"] for r in rs)
        summary[c] = {"n": n, "gold_version_in_context": round(sum(r["gold_in_context"] for r in rs) / n, 4),
                      "gold_version_top1": round(sum(r["gold_top1"] for r in rs) / n, 4),
                      "latency_p50_s": secs[n // 2], "latency_p95_s": secs[int(n * 0.95)]}
        json.dump(rs, open(WORK / f"retrieval_{c}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1,
                  default=str)
    out = WORK / ("retrieval_variants.json" if args.variants else "retrieval_summary.json")
    json.dump(summary, open(out, "w"), indent=1)
    print(json.dumps(summary, indent=1))
    gr.close()


if __name__ == "__main__":
    main()

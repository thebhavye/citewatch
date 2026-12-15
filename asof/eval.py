"""FiscalQA Pro R3 (209 scored questions): every retriever, same text, same LLM, official scorer.

Conditions
  closed        no context (the model alone)
  vec_static    vector RAG over the current text of every article (the benchmark's "static RAG")
  vec_all       vector RAG over every version, no notion of time
  vec_date      vector RAG over every version, filtered to versions valid on the question date
  graph         SelfGraph on HydraDB: passages read as_of the question date
  oracle        the gold version (upper bound)

The question date comes from the question text (parse_question_date), never from the gold labels.
Each row records retrieval, generation and total cost (USD) and latency (s).

Usage: python eval.py COND [COND ...] [--limit N] [--workers 4]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from common import (BENCH_REPO, EMBED_PRICE, GEN_MODEL, WORK, generate, load_corpus, load_questions,
                    parse_question_date, build_context, save_responses)

K_ARTICLES = 5


def iso(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


class Corpus:
    def __init__(self):
        df = load_corpus()
        self.by_id = {r["id"]: r for r in df.to_dict("records")}

    def rows(self, version_ids: list[str]) -> list[dict]:
        out = []
        for vid in version_ids:
            r = self.by_id[vid]
            out.append({"num": r["num"], "date_debut": iso(r["date_debut"]), "date_fin": iso(r["date_fin"]),
                        "texte_clean": r["texte_clean"]})
        return out


# --- retrievers: question -> ranked version ids, plus retrieval cost/latency ----------------

def make_vector(mode: str):
    from vector import VectorIndex
    idx = VectorIndex()

    def run(q: dict, date: str | None) -> dict:
        t0 = time.perf_counter()
        hits = idx.retrieve(q["prompt"], mode, date, K_ARTICLES)
        return {"versions": [h["version_id"] for h in hits], "ret_seconds": time.perf_counter() - t0,
                "ret_cost": len(q["prompt"]) / 4 * EMBED_PRICE / 1e6}
    return run


def make_graph(params: str = "off"):
    """The graph retriever. `graph` is the configuration scored before any failure was looked at (no parameter
    index); `graph_params` adds the parameter index, built after reading the misses, so it is reported apart."""
    from graph_retriever import GraphRetriever
    gr = GraphRetriever(params=params)

    def run(q: dict, date: str | None) -> dict:
        t0 = time.perf_counter()
        res = gr.retrieve(q["prompt"], date, K_ARTICLES)
        return {"versions": res["versions"], "path": res["path"], "ret_seconds": time.perf_counter() - t0,
                "ret_cost": 0.0}
    return run


def make_oracle():
    def run(q: dict, date: str | None) -> dict:
        return {"versions": [q["gold"]["version_id"]], "ret_seconds": 0.0, "ret_cost": 0.0}
    return run


def make_closed():
    def run(q: dict, date: str | None) -> dict:
        return {"versions": None, "ret_seconds": 0.0, "ret_cost": 0.0}
    return run


MAKERS = {"closed": make_closed, "vec_static": lambda: make_vector("static"), "vec_all": lambda: make_vector("all"),
          "vec_date": lambda: make_vector("date"), "graph": make_graph,
          "graph_params": lambda: make_graph("interleave"), "oracle": make_oracle}


def run_condition(cond: str, qs: list[dict], corpus: Corpus, workers: int, fresh: bool = False) -> list[dict]:
    retrieve = MAKERS[cond]()
    out_path = WORK / f"responses_{cond}.json"
    # answers already in work/ are reused (a rerun only re-scores them); --fresh asks the LLM again
    done = {} if fresh or not out_path.exists() else {r["qid"]: r for r in json.load(open(out_path, encoding="utf-8"))}

    def one(q: dict) -> dict:
        if q["qid"] in done and done[q["qid"]].get("response_text"):
            return done[q["qid"]]
        date = parse_question_date(q["prompt"])
        r = retrieve(q, date)
        ctx = None if r["versions"] is None else build_context(corpus.rows(r["versions"]), q["prompt"])
        g = generate(q["prompt"], ctx)
        return {"qid": q["qid"], "model": GEN_MODEL, "condition": cond,
                "retrieved_version_id": (r["versions"] or [None])[0],
                "retrieved_version_ids": r["versions"], "gold_version_id": q["gold"]["version_id"],
                "gold_in_context": bool(r["versions"]) and q["gold"]["version_id"] in r["versions"],
                "path": r.get("path"), "response_text": g["text"],
                "in_tokens": g["in_tokens"], "out_tokens": g["out_tokens"],
                "cost_usd": r["ret_cost"] + g["gen_cost"], "ret_seconds": r["ret_seconds"],
                "latency_s": r["ret_seconds"] + g["gen_seconds"]}

    rows = []
    # the graph retriever holds one event loop; keep its retrieval sequential, generation is the slow part
    with ThreadPoolExecutor(1 if cond == "graph" else workers) as ex:
        for i, row in enumerate(ex.map(one, qs), 1):
            rows.append(row)
            if i % 20 == 0:
                save_responses(rows, cond)
                print(f"  {cond}: {i}/{len(qs)}", flush=True)
    save_responses(rows, cond)
    return rows


def score(cond: str) -> dict:
    """The benchmark's own scorer (scripts/score_nuggets.py), run as its README runs it for the paper's tables."""
    path, dump = WORK / f"responses_{cond}.json", WORK / f"scored_{cond}.json"
    out = subprocess.run([sys.executable, str(BENCH_REPO / "scripts" / "score_nuggets.py"), str(path),
                          "--regime", "R3", "--include-excluded", "--dump-per-question", str(dump)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    recs = json.load(open(dump, encoding="utf-8"))
    table = [l for l in out.stdout.splitlines() if cond in l]
    return {"scorer_line": table[-1].strip() if table else None, "n_scored": len(recs),
            "strict": sum(r["strict"] for r in recs) / len(recs),
            "coverage": sum(r["coverage"] for r in recs) / len(recs)}


def summarize(cond: str, rows: list[dict]) -> dict:
    n = len(rows)
    lat = sorted(r["latency_s"] for r in rows)
    return {"condition": cond, "n": n,
            "gold_version_in_context": sum(r["gold_in_context"] for r in rows) / n if rows[0]["retrieved_version_ids"] is not None else None,
            "gold_version_top1": sum(r["retrieved_version_id"] == r["gold_version_id"] for r in rows) / n,
            "cost_per_q_usd": sum(r["cost_usd"] for r in rows) / n,
            "latency_mean_s": sum(lat) / n, "latency_p50_s": lat[n // 2], "latency_p95_s": lat[int(n * 0.95)]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("conds", nargs="+", choices=list(MAKERS))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--fresh", action="store_true", help="ignore saved answers and ask the LLM again")
    args = ap.parse_args()
    qs = load_questions()
    if args.limit:
        qs = qs[: args.limit]
    corpus = Corpus()
    for cond in args.conds:
        rows = run_condition(cond, qs, corpus, args.workers, args.fresh)
        s = {**summarize(cond, rows), **score(cond)}
        print(json.dumps(s))
        json.dump(s, open(WORK / f"summary_{cond}.json", "w"), indent=1)


if __name__ == "__main__":
    main()

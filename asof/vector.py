"""Vector RAG baselines over the same CGI text, with the same embedder and generator.

One index holds every unique chunk of every version. Each chunk knows every
(article, version) that contains it. Three retrieval modes read that index:

  static : only chunks of the current text (a normal legal RAG over today's code)
  all    : every chunk of every version, no notion of time; a chunk maps to the
           newest version that contains it
  date   : only chunks of versions in force on the question's date (metadata filter)

Build: python vector.py build      (resumable; caches embeddings in work/)
"""
from __future__ import annotations

import json
import sys
import time

import numpy as np
import pandas as pd

from chunks import chunk_key, embed_text, split_chunks
from common import EMBED_DIM, EMBED_PRICE, WORK, embed, load_corpus, version_current

EMB = WORK / "vec_emb.npy"
META = WORK / "vec_meta.json"
BATCH = 100


def build_meta(df: pd.DataFrame) -> dict:
    keys, texts, owners = {}, [], []
    current_ids = set()
    for _, g in df.groupby("cid"):
        v = version_current(g)
        if v is not None:
            current_ids.add(v["id"])
    for r in df.itertuples():
        for c in split_chunks(r.texte_clean):
            k = chunk_key(r.num, c)
            if k not in keys:
                keys[k] = len(texts)
                texts.append(embed_text(r.num, c))
                owners.append([])
            owners[keys[k]].append(r.id)
    versions = {r.id: {"cid": r.cid, "num": r.num, "start": str(r.date_debut.date()),
                       "end": str(r.date_fin.date()) if pd.notna(r.date_fin) else "2999-01-01",
                       "current": r.id in current_ids} for r in df.itertuples()}
    return {"texts": texts, "owners": owners, "versions": versions}


def build() -> None:
    df = load_corpus()
    meta = build_meta(df)
    json.dump(meta, open(META, "w", encoding="utf-8"), ensure_ascii=False)
    n = len(meta["texts"])
    emb = np.load(EMB) if EMB.exists() else np.zeros((0, EMBED_DIM), dtype=np.float32)
    print(f"{n} unique chunks, {len(emb)} already embedded", flush=True)
    t0, chars, start = time.time(), 0, len(emb)
    for i in range(len(emb), n, BATCH):
        batch = meta["texts"][i:i + BATCH]
        vecs = np.asarray(embed(batch, "RETRIEVAL_DOCUMENT"), dtype=np.float32)
        emb = np.concatenate([emb, vecs])
        chars += sum(len(t) for t in batch)
        if (i // BATCH) % 10 == 0:
            np.save(EMB, emb)
            rate = (len(emb) - start) / max(1, time.time() - t0)
            print(f"  {len(emb)}/{n}  {(n - len(emb)) / max(rate, 1e-9) / 60:.0f} min left", flush=True)
    np.save(EMB, emb)
    total_chars = sum(len(t) for t in meta["texts"])
    stats = {"chunks": n, "embed_tokens_est": total_chars // 4,
             "embed_cost_usd_est": round(total_chars / 4 * EMBED_PRICE / 1e6, 2)}
    json.dump(stats, open(WORK / "vec_build.json", "w"))
    print(stats)


class VectorIndex:
    def __init__(self):
        self.meta = json.load(open(META, encoding="utf-8"))
        emb = np.load(EMB)
        self.emb = emb / np.linalg.norm(emb, axis=1, keepdims=True)
        self.versions = self.meta["versions"]
        self.owners = self.meta["owners"]
        self.is_current = np.array([any(self.versions[v]["current"] for v in o) for o in self.owners])

    def _valid(self, vid: str, date: str) -> bool:
        v = self.versions[vid]
        return v["start"] <= date <= v["end"]

    def retrieve(self, query: str, mode: str, date: str | None, k_articles: int = 5) -> list[dict]:
        """Top distinct articles as [{cid, version_id, score}], best first."""
        q = np.asarray(embed([query], "RETRIEVAL_QUERY")[0], dtype=np.float32)
        scores = self.emb @ (q / np.linalg.norm(q))
        if mode == "static":
            scores = np.where(self.is_current, scores, -1.0)
        order = np.argsort(-scores)
        out, seen = [], set()
        for idx in order[:5000]:
            if scores[idx] <= -1.0:
                break
            owners = self.owners[idx]
            if mode == "static":
                cands = [v for v in owners if self.versions[v]["current"]]
            elif mode == "date":
                cands = [v for v in owners if date and self._valid(v, date)]
            else:  # all: newest version holding the chunk
                cands = sorted(owners, key=lambda v: self.versions[v]["start"])[-1:]
            if not cands:
                continue
            # several valid versions can share a date boundary: prefer latest start, longest life
            vid = sorted(cands, key=lambda v: (self.versions[v]["start"], self.versions[v]["end"]))[-1]
            cid = self.versions[vid]["cid"]
            if cid in seen:
                continue
            seen.add(cid)
            out.append({"cid": cid, "version_id": vid, "score": float(scores[idx])})
            if len(out) == k_articles:
                break
        return out


if __name__ == "__main__":
    if sys.argv[1:] == ["build"]:
        build()

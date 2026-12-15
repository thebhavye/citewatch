"""The parameter index: every Parameter entity in the graph, embedded once, so a question about a figure
("à partir de quel montant…", "quel taux…") finds the parameter that holds it, and the graph walks
Parameter <-HAS_PARAMETER- Article to the article that sets it.

The entities come from the graph (`entities.iterate(type="Parameter")`), not from the corpus. Each was named
at load time from the words before its figure, so its name reads like the question that asks for it.
SelfGraph's own entity search finds the same parameters, but takes ~8 s a call on 38k entities on HydraDB;
this index embeds the same names with the embedder the vector baseline uses and answers in milliseconds.

Build: python param_index.py build [--namespace cgi4]      -> work/param_meta.json, work/param_emb.npy
"""
from __future__ import annotations

import asyncio
import json
import sys

import numpy as np

from common import WORK, embed

META = WORK / "param_meta.json"
EMB = WORK / "param_emb.npy"


async def _read(namespace: str) -> list[dict]:
    from graph import connect
    out = []
    async with connect(namespace) as g:
        async for e in g.entities.iterate(type="Parameter", limit=500):
            p = e.properties
            out.append({"id": e.id, "name": e.name, "cid": p.get("cid"), "article": p.get("article"),
                        "label": p.get("label"), "unit": p.get("unit")})
            if len(out) % 5000 == 0:
                print(f"  read {len(out)}", flush=True)
    return out


def build(namespace: str = "cgi4") -> None:
    params = asyncio.run(_read(namespace))
    print(f"{len(params)} parameters", flush=True)
    texts = [p["name"].split(" : ", 1)[-1] for p in params]  # the verbatim phrase before the figure, and its unit
    vecs = []
    for i in range(0, len(texts), 256):
        vecs.extend(embed(texts[i:i + 256], "RETRIEVAL_DOCUMENT"))
        if (i // 256) % 20 == 0:
            print(f"  embedded {i + 256}/{len(texts)}", flush=True)
    emb = np.asarray(vecs, dtype=np.float32)
    np.save(EMB, emb / np.linalg.norm(emb, axis=1, keepdims=True))
    json.dump({"namespace": namespace, "params": params}, open(META, "w", encoding="utf-8"), ensure_ascii=False)


class ParamIndex:
    def __init__(self):
        self.params = json.load(open(META, encoding="utf-8"))["params"]
        self.emb = np.load(EMB)

    def search(self, query: str, k: int = 10, qvec: np.ndarray | None = None) -> list[dict]:
        if qvec is None:
            qvec = np.asarray(embed([query], "RETRIEVAL_QUERY")[0], dtype=np.float32)
        s = self.emb @ (qvec / np.linalg.norm(qvec))
        return [{**self.params[i], "score": round(float(s[i]), 4)} for i in np.argsort(-s)[:k]]


if __name__ == "__main__":
    if sys.argv[1:2] == ["build"]:
        build(sys.argv[3] if sys.argv[2:3] == ["--namespace"] else "cgi4")
    else:
        idx = ParamIndex()
        for h in idx.search(" ".join(sys.argv[1:])):
            print(h["score"], h["article"], h["name"][:100])

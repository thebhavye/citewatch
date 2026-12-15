"""Retrieve from the Citewatch graph (SelfGraph on HydraDB, namespace cgi4): find the articles, then read the law as_of the date.

The vector baselines and this retriever share one embedder and one chunk index; what differs is what the graph knows.

1. Which articles: articles the question names ("article 156", "l'article 1466 A") are resolved first; then
   articles ranked by the shared chunk index over every version ever in force (time-agnostic recall: a
   question about 2009 still finds an article whose wording changed since).
2. Which version: for each article, one `neighbors(article, IN_FORCE, as_of=date)` read. Supersede retired
   every older IN_FORCE fact when the next version took effect, so the graph returns the single version in
   force that day; an article not in force that day (repealed, not yet created) returns nothing and is dropped.
3. What it cites: the top article's REFERS_TO neighbours as_of the date are added when there is room.
4. Its figures: the parameters the top article sets that day (Article -HAS_PARAMETER-> Parameter -HAS_VALUE->
   Value, as_of the date) go into the path, each with the relation id that proves it.

Every answer returns its path: date read, named articles, hits, the IN_FORCE relation and validity chosen for
each article, the citations followed and the parameters in force.
"""
from __future__ import annotations

import asyncio
import threading
import time

import numpy as np

from checker import display
from common import embed, load_corpus
from graph import connect
from params import SCHEMA
from refs import RefFinder


class GraphRetriever:
    def __init__(self, namespace: str = "cgi4", index=None, follow_refs: bool = True, params: str = "interleave",
                 n_param: int = 2):
        from vector import VectorIndex
        self.ns, self.follow_refs, self.params_mode, self.n_param = namespace, follow_refs, params, n_param
        self.pidx = None
        if params != "off":
            from param_index import ParamIndex
            self.pidx = ParamIndex()
        df = load_corpus()
        self.finder = RefFinder(set(df.num))
        latest = df.sort_values("date_debut").groupby("num").tail(1)
        self.num_to_cid = dict(zip(latest.num, latest.cid))
        self.cid_to_num = dict(zip(latest.cid, latest.num))
        self.idx = index or VectorIndex()
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.g = connect(namespace, schema=SCHEMA, contradiction="supersede")
        self._call(self.g.__aenter__())

    def _call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()

    # --- step 1: candidate articles ------------------------------------------------------------------
    def candidates(self, query: str, n: int = 30) -> tuple[list[str], list[dict], list[dict]]:
        named = []
        for ref in self.finder.find(query):
            cid = self.num_to_cid.get(ref.num)
            if cid and cid not in named:
                named.append(cid)
        q = np.asarray(embed([query], "RETRIEVAL_QUERY")[0], dtype=np.float32)
        scores = self.idx.emb @ (q / np.linalg.norm(q))
        # parameters: the figures the graph extracted, each named by the words that introduce it in the law
        phits, pseen = [], set()
        if self.pidx is not None:
            for h in self.pidx.search(query, k=40, qvec=q):
                if h["cid"] not in pseen:
                    pseen.add(h["cid"])
                    phits.append(h)
        ranked, seen = [], set()
        for i in np.argsort(-scores)[:3000]:
            for vid in self.idx.owners[i]:
                cid = self.idx.versions[vid]["cid"]
                if cid not in seen:
                    seen.add(cid)
                    ranked.append({"cid": cid, "score": round(float(scores[i]), 4)})
            if len(ranked) >= n:
                break
        return named, ranked, phits[: self.n_param]

    # --- step 2-4: the graph, read as_of the date ------------------------------------------------------
    async def in_force(self, cid: str, date: str | None) -> dict | None:
        nb = await self.g.neighbors(f"article:{cid.lower()}", depth=1, direction="out", types=["IN_FORCE"],
                                    as_of=date)
        for r in nb.relations:
            if r.type == "IN_FORCE" and r.properties.get("version_id"):
                return {"cid": cid, "num": self.cid_to_num.get(cid), "version_id": r.properties["version_id"],
                        "relation": r.id, "since": r.event_time.date().isoformat() if r.event_time else None}
        return None

    async def refers_to(self, cid: str, date: str | None) -> list[str]:
        nb = await self.g.neighbors(f"article:{cid.lower()}", depth=1, direction="out", types=["REFERS_TO"],
                                    as_of=date)
        return [r.to_entity.split(":", 1)[1].upper() for r in nb.relations if r.type == "REFERS_TO"]

    async def params(self, cid: str, date: str | None) -> list[dict]:
        nb = await self.g.neighbors(f"article:{cid.lower()}", depth=2, direction="out",
                                    types=["HAS_PARAMETER", "HAS_VALUE"], as_of=date)
        ents = {n.entity.id: n.entity for n in nb.neighbors}
        out = []
        for r in nb.relations:
            if r.type == "HAS_VALUE" and r.from_entity in ents and r.to_entity in ents:
                v = ents[r.to_entity]
                if not v.properties.get("absent"):
                    out.append({"parameter": ents[r.from_entity].name, "value": display(v.properties, v.name),
                                "relation": r.id})
        return out

    async def _retrieve(self, query: str, date: str | None, k: int) -> dict:
        t0 = time.perf_counter()
        named, ranked, phits = self.candidates(query)
        t_vec = time.perf_counter() - t0
        idx_order = [h["cid"] for h in ranked]
        par_order = [h["cid"] for h in phits]
        if self.params_mode == "first":
            merged = par_order + idx_order
        elif self.params_mode == "interleave":  # index #1, parameter #1, index #2, parameter #2, ...
            merged = [c for pair in zip(idx_order, par_order + [None] * len(idx_order)) for c in pair if c]
        else:
            merged = idx_order
        order = list(dict.fromkeys(named + merged))
        score = {h["cid"]: h["score"] for h in ranked}
        via_param = {h["cid"]: h for h in phits}
        chosen, dropped = [], []
        for cid in order:
            v = await self.in_force(cid, date)
            if v is None:
                dropped.append(cid)
                continue
            via = ("named in the question" if cid in named else
                   "parameter + text index" if cid in via_param and cid in idx_order[:5] else
                   "parameter" if cid in via_param else "text index")
            chosen.append({**v, "score": score.get(cid), "named": cid in named, "via": via,
                           "parameter": via_param.get(cid, {}).get("id")})
            if len(chosen) == k:
                break
        cited = []
        if self.follow_refs and chosen and len(chosen) == k:
            # the top article's citations, read at the date, replace the weakest index hit (never a named one)
            have = {c["cid"] for c in chosen}
            for cid in (await self.refers_to(chosen[0]["cid"], date))[:1]:
                if cid in have:
                    continue
                v = await self.in_force(cid, date)
                if v and not chosen[-1]["named"]:
                    chosen[-1] = {**v, "score": None, "named": False, "via": f"REFERS_TO from {chosen[0]['num']}"}
                    cited.append(cid)
        params = await self.params(chosen[0]["cid"], date) if chosen else []
        path = {"as_of": date, "named_in_question": [self.cid_to_num.get(c) for c in named],
                "articles": chosen, "not_in_force_on_date": [self.cid_to_num.get(c) for c in dropped[:10]],
                "followed_citations": [self.cid_to_num.get(c) for c in cited], "parameters_in_force": params[:30],
                "parameter_hits": [{"article": h["article"], "parameter": h["id"], "name": h["name"], "score": h["score"]}
                                   for h in phits],
                "seconds": {"index": round(t_vec, 3), "graph": round(time.perf_counter() - t0 - t_vec, 3)}}
        return {"versions": [c["version_id"] for c in chosen], "path": path}

    def retrieve(self, query: str, date: str | None, k: int = 5) -> dict:
        return self._call(self._retrieve(query, date, k))

    def close(self):
        self._call(self.g.__aexit__(None, None, None))


if __name__ == "__main__":
    import json
    import sys
    gr = GraphRetriever()
    print(json.dumps(gr.retrieve(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None), ensure_ascii=False,
                     indent=1, default=str))
    gr.close()

"""Citewatch web app: ask the French tax code as it stood on a date, check a document's citations, read an article's history.

    python app.py            -> http://127.0.0.1:8000

Every response carries its path (the graph reads that produced it) and its sources (version ids, validity windows,
Legifrance links, the passages quoted), so a professional can check each answer instead of trusting it.
"""
from __future__ import annotations

import dataclasses
import time
from datetime import date as _date
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from answer import LEGIFRANCE, AsOf
from library import Library

app = FastAPI(title="Citewatch")
STATIC = Path(__file__).parent / "static"
engine: AsOf | None = None
library: Library | None = None


def get() -> AsOf:
    global engine
    if engine is None:
        engine = AsOf()
    return engine


def lib() -> Library:
    global library
    if library is None:
        e = get()
        library = Library(e.checker, e.gr.g, e.gr._call)
    return library


def run(coro):
    return get().gr._call(coro)


class Doc(BaseModel):
    title: str
    text: str
    date: str
    client: str = ""
    kind: str = "note"


class Ask(BaseModel):
    question: str
    date: str | None = None


class Check(BaseModel):
    text: str
    date: str | None = None


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.post("/api/ask")
def ask(req: Ask):
    if not req.question.strip():
        raise HTTPException(400, "empty question")
    return get().ask(req.question.strip(), req.date or None)


@app.post("/api/check")
def check(req: Check):
    e = get()
    t0 = time.perf_counter()
    findings = e.gr._call(e.checker.check(e.gr.g, req.text, req.date or None))
    out = []
    for f in findings:
        d = dataclasses.asdict(f)
        if f.version:
            d["url"] = LEGIFRANCE.format(f.version["version_id"])
        d["case_law"] = [{"id": j, "url": f"https://www.legifrance.gouv.fr/juri/id/{j}"} for j in f.case_law]
        out.append(d)
    return {"findings": out, "seconds": round(time.perf_counter() - t0, 2)}


@app.get("/api/article/{num}")
def article(num: str, date: str | None = None):
    e = get()
    cid = e.checker.num_to_cid.get(num)
    if not cid:
        raise HTTPException(404, f"article {num} not in the CGI corpus")
    ck, g = e.checker, e.gr.g

    async def read():
        chain = await ck.chain(g, cid)
        when = date or time.strftime("%Y-%m-%d")
        params = await ck.params_at(g, cid, when)
        hist = {}
        for pid, p in list(params.items())[:25]:
            hist[pid] = {"label": p["label"], "unit": p["unit"], "in_force": p["display"], "since": p["since"],
                         "history": await ck.history(g, pid), "evidence": await ck.quote(g, p["relation"])}
        vid = await ck.in_force_graph(g, cid, when)
        return {"num": num, "cid": cid, "date": when, "in_force": vid,
                "versions": [{"version_id": v.version_id or None, "from": v.start, "to": v.end,
                              "url": LEGIFRANCE.format(v.version_id) if v.version_id else None,
                              "case_law": len(ck.decisions(v.version_id, 1000)) if v.version_id else 0} for v in chain],
                "parameters": hist}
    return e.gr._call(read())


# ---- the firm's document library -----------------------------------------------------------------------------
@app.get("/api/library")
def library_list():
    t0 = time.perf_counter()
    docs = run(lib().documents())
    for d in docs:
        for c in d["citations"]:
            for k in ("version_then", "version_now"):
                if c.get(k):
                    c[k + "_url"] = LEGIFRANCE.format(c[k])
            for f in c.get("figures") or []:
                if f.get("changed_in"):
                    f["changed_in_url"] = LEGIFRANCE.format(f["changed_in"])
    return {"documents": docs, "seconds": round(time.perf_counter() - t0, 2)}


def _links(docs):
    for d in docs:
        for c in d["citations"]:
            for k in ("version_then", "version_now"):
                v = c.get(k)
                vid = v.get("version_id") if isinstance(v, dict) else v
                if vid:
                    c[k] = vid
                    c[k + "_url"] = LEGIFRANCE.format(vid)
            for f in c.get("figures") or []:
                if f.get("changed_in"):
                    f["changed_in_url"] = LEGIFRANCE.format(f["changed_in"])
    return docs


@app.get("/api/library/review")
def library_review(on: str):
    """The whole library judged against the law in force on a chosen day instead of today."""
    try:
        _date.fromisoformat(on)
    except ValueError:
        raise HTTPException(400, "on must be a date, YYYY-MM-DD")
    t0 = time.perf_counter()
    docs = _links(run(lib().review(on)))
    return {"on": on, "documents": docs, "seconds": round(time.perf_counter() - t0, 2)}


@app.post("/api/library")
def library_add(doc: Doc):
    if not doc.text.strip() or not doc.title.strip():
        raise HTTPException(400, "title and text are required")
    t0 = time.perf_counter()
    out = run(lib().add(doc.title.strip(), doc.text, doc.date, doc.client, doc.kind))
    out["seconds"] = round(time.perf_counter() - t0, 2)
    return out


@app.get("/api/library/impact/{num}")
def library_impact(num: str):
    out = run(lib().affected_by(num))
    for d in out["documents"]:
        for v in d["versions_since"]:
            v["url"] = LEGIFRANCE.format(v["version_id"])
    return out


@app.get("/api/library/changes")
def library_changes(since: str, until: str | None = None):
    out = run(lib().changes(since, until))
    for c in out:
        for v in c["new_versions"]:
            v["url"] = LEGIFRANCE.format(v["version_id"])
    return {"since": since, "changes": out}


if __name__ == "__main__":
    import uvicorn
    get()  # load the corpus, indexes and graph connection before the first request
    for attempt in range(3):  # warm the graph's schedule of future versions and the retriever; a slow node only
        try:                  # delays this, the first request warms whatever is left
            run(lib().documents())
            get().sources("Quel est le taux normal de la taxe sur la valeur ajoutée ?", "2010-06-01")
            break
        except Exception as exc:  # noqa: BLE001
            print(f"warm-up attempt {attempt + 1} failed: {exc!s:.200}", flush=True)
    print("Citewatch ready on http://127.0.0.1:8000", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=8000)

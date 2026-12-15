"""Citewatch web app: ask the French tax code as it stood on a date, check a document's citations, read an article's history.

    python app.py            -> http://127.0.0.1:8000

Every response carries its path (the graph reads that produced it) and its sources (version ids, validity windows,
Legifrance links, the passages quoted), so a professional can check each answer instead of trusting it.
"""
from __future__ import annotations

import dataclasses
import os
import re
import time
import uuid
from datetime import date as _date
from pathlib import Path

from fastapi import Cookie, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from answer import LEGIFRANCE, AsOf
from formats import as_word
from library import MOST, Library
from redline import NotWord, Word, from_text, key, places, redline
from translate import all_english, english
from wording import is_english

app = FastAPI(title="Citewatch")
STATIC = Path(__file__).parent / "static"
app.mount("/samples", StaticFiles(directory=STATIC / "samples"), name="samples")
ASKS_PER_HOUR = int(os.environ.get("CITEWATCH_ASKS_PER_HOUR", "200"))  # past it, the page shows the law without a written answer
asked: list[float] = []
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
    title: str = Field(max_length=200)
    text: str = Field(max_length=400_000)
    date: str
    client: str = ""
    kind: str = "note"


class Ask(BaseModel):
    question: str = Field(max_length=2_000)
    date: str | None = None


class Check(BaseModel):
    text: str = Field(max_length=400_000)
    date: str | None = None
    skip: list[str] = []  # ids of the findings the reader rejected
    update: list[str] = []  # ids of the figures to bring to today's law


class Quote(BaseModel):
    quote: str = Field(max_length=1_000)
    version: str = Field(max_length=40)


class Quotes(BaseModel):
    quotes: list[Quote] = Field(max_length=40)


def _owner(cw: str | None) -> str | None:
    return cw if cw and re.fullmatch(r"[0-9a-f]{32}", cw) else None


@app.get("/")
def index(cw: str | None = Cookie(default=None)):
    """The app. Each browser gets a random id of its own, so the documents it keeps are shown to nobody else."""
    page = FileResponse(STATIC / "index.html")
    if _owner(cw) is None:
        page.set_cookie("cw", uuid.uuid4().hex, max_age=31_536_000, httponly=True, samesite="lax")
    return page


@app.post("/api/ask")
def ask(req: Ask):
    if not req.question.strip():
        raise HTTPException(400, "empty question")
    now = time.time()
    asked[:] = [t for t in asked if now - t < 3600]
    if write := len(asked) < ASKS_PER_HOUR:
        asked.append(now)
    return get().ask(req.question.strip(), req.date or None, write)


@app.post("/api/check")
def check(req: Check):
    e = get()
    t0 = time.perf_counter()
    findings = run(lib().check(req.text, req.date or None))
    out = []
    for f in findings:
        d = dataclasses.asdict(f) | {"id": key(f)}
        for x in d["figures"]:
            x["id"], x["at"] = key(f, x), places(req.text, f, x)
        if f.version:
            d["url"] = LEGIFRANCE.format(f.version["version_id"])
        d["case_law"] = [{"id": j, "url": f"https://www.legifrance.gouv.fr/juri/id/{j}"} for j in f.case_law]
        out.append(d)
    return {"findings": out, "english": is_english(req.text), "seconds": round(time.perf_counter() - t0, 2)}


WORD = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _word(data: bytes) -> Word:
    try:
        return Word(*as_word(data))
    except NotWord as exc:
        raise HTTPException(400, str(exc)) from exc


async def _body(req: Request) -> bytes:
    data = await req.body()
    if len(data) > 25_000_000:
        raise HTTPException(413, "The file is larger than 25 MB.")
    return data


@app.post("/api/read")
async def read_file(req: Request):
    """The text of a document as the check reads it, with each footnote where its mark stands, and its date."""
    word = await run_in_threadpool(_word, await _body(req))
    if not word.text.strip():
        raise HTTPException(400, "This document has no text to check.")
    return {"text": word.text, "created": word.created()}


@app.post("/api/translate")
def translate(req: Quotes):
    """English for sentences of the law, and only of the law: a text no version on file states is not sent anywhere."""
    around = {}
    for q in req.quotes:
        law, said = get().text.get(q.version, ""), q.quote.strip()
        at = law.find(said.strip("…").strip())
        if at >= 0 and len(said) > 10:
            around[said] = law[max(0, at - 1200):at + len(said) + 200]
    return {"english": all_english(list(around), around)}


def _redlined(data: bytes, date: str | None, skip: list[str], update: list[str]) -> Response:
    """The Word file with each wrong figure as a tracked change and the law that proves it in a margin comment."""
    word = _word(data)
    done = redline(word, run(lib().check(word.text, date or word.created())), set(skip), english, set(update))
    return Response(word.save(), media_type=WORD, headers={f"X-{k.title()}": str(v) for k, v in done.items()})


@app.post("/api/redline")
async def redline_file(req: Request, date: str | None = None, skip: list[str] = Query(default=[]),
                       update: list[str] = Query(default=[])):
    return await run_in_threadpool(_redlined, await _body(req), date, skip, update)


@app.post("/api/redline-text")
def redline_text(req: Check):
    return _redlined(from_text(req.text), req.date, req.skip, req.update)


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
def library_list(cw: str | None = Cookie(default=None)):
    t0 = time.perf_counter()
    docs = run(lib().documents(_owner(cw)))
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
def library_review(on: str, cw: str | None = Cookie(default=None)):
    """The whole library judged against the law in force on a chosen day instead of today."""
    try:
        _date.fromisoformat(on)
    except ValueError:
        raise HTTPException(400, "on must be a date, YYYY-MM-DD")
    t0 = time.perf_counter()
    docs = _links(run(lib().review(on, _owner(cw))))
    return {"on": on, "documents": docs, "seconds": round(time.perf_counter() - t0, 2)}


@app.post("/api/library")
def library_add(doc: Doc, cw: str | None = Cookie(default=None)):
    owner = _owner(cw)
    if owner is None:
        raise HTTPException(400, "Reload the page first: your browser has no workspace yet.")
    if not doc.text.strip() or not doc.title.strip():
        raise HTTPException(400, "title and text are required")
    if sum(d["own"] for d in run(lib().documents(owner))) >= MOST:
        raise HTTPException(409, f"Your workspace is full ({MOST} documents). Remove one first.")
    t0 = time.perf_counter()
    out = run(lib().add(doc.title.strip(), doc.text, doc.date, doc.client, doc.kind, owner))
    out["seconds"] = round(time.perf_counter() - t0, 2)
    return out


@app.delete("/api/library/{did}")
def library_remove(did: str, cw: str | None = Cookie(default=None)):
    owner = _owner(cw)
    if owner is None or not run(lib().remove(did, owner)):
        raise HTTPException(404, "This document is not in your workspace.")
    return {"removed": did}


@app.get("/api/library/impact/{num}")
def library_impact(num: str, cw: str | None = Cookie(default=None)):
    out = run(lib().affected_by(num, _owner(cw)))
    for d in out["documents"]:
        for v in d["versions_since"]:
            v["url"] = LEGIFRANCE.format(v["version_id"])
    return out


@app.get("/api/library/changes")
def library_changes(since: str, until: str | None = None, cw: str | None = Cookie(default=None)):
    out = run(lib().changes(since, until, _owner(cw)))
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

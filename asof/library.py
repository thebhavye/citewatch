"""A tax firm's document library in the graph, and what the law's changes do to it.

A firm's memos, opinion letters and templates cite CGI articles and quote their figures. Two things go wrong:
a document about an earlier tax year must apply the law of that year, and a document that was right when written
goes stale when the figure it quotes changes. Citewatch keeps both in one graph with the code itself:

    Document -CITES-> Article -IN_FORCE-> Version          (as_of: which text governed)
                      Article -HAS_PARAMETER-> Parameter -HAS_VALUE-> Value   (as_of: which figure)

Ingest (`add`): the document text is a SelfGraph source (`insert.text`, `source_id="doc:<id>"`, `event_time` = the
document date, `replace_source` so a revision retires the citations it dropped). Each citation is a CITES fact with the
sentence as evidence, so `relations.evidence` points at the document version that made it, and its properties hold
the date it applies to and every figure it quotes, each with its verdict at that date.

Two verdicts per figure:
    then  : against the law in force on the date the paragraph applies to (stated date, tax year, else doc date)
    now   : against the law in force today, so a figure that was right and has since changed is `stale since D`

Impact (`affected_by`): an article's CITES facts read backwards (`neighbors(article, direction="in")`) give every
document that relies on it; each comes with what changed after the date it applies to.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
import time
from datetime import date as _date

from checker import FIGURE, Checker, figures_in, norm_figure, paragraph, place, same_figure, same_place, sentence_at
from wording import amount, is_english

LIBRARY = "library:main"  # the demo firm; a visitor's own documents hang from library:<their id>
MOST = 40  # documents one visitor can keep
VERDICTS = ("error_at_the_time", "stale", "current", "no_figure")
FIG_KEYS = ("quoted", "verdict", "value_then", "value_now", "changed_on", "changed_to", "changed_in", "parameter",
            "correction_then", "article_repealed_now", "upcoming_on", "upcoming_to", "upcoming_in")


def worst(verdicts) -> str:
    vs = list(verdicts)
    return next((v for v in VERDICTS if v in vs), "no_figure")


def doc_id(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40]
    return f"{slug}-{hashlib.sha1(title.encode()).hexdigest()[:6]}"


def today() -> str:
    return _date.today().isoformat()


class Library:
    def __init__(self, checker: Checker, g, call):
        self.ck, self.g, self._call = checker, g, call
        self._reviews: dict = {}

    # --- verdicts ---------------------------------------------------------------------------------------
    async def _verdicts(self, cid: str, when: str, quoted: list[tuple[float, str, str]], version_text: str) -> list[dict]:
        """Each quoted figure against the law in force on `when`: the parameter in force, else the text in force."""
        items = await self.ck.check_figures(self.g, cid, when, quoted)
        text_figs = {(a, b) for a, b, _ in figures_in(version_text or "")}
        for it in items:
            if it["status"] == "not_in_force_text":
                val, kind = amount(it["quoted"])
                if (val, kind) in text_figs:
                    it.update(status="ok", in_force=it["quoted"], parameter=None)
        return items

    async def analyse(self, text: str, doc_date: str, now: str | None = None, found=None) -> list[dict]:
        """Every citation in a document, with each figure judged then (its governing date) and now (today, or the
        reference date `now`, so the library can be reviewed against the law as it will stand on a later day).
        `found` takes findings already checked, so they are not checked twice."""
        now = now or today()
        out, seen = [], set()
        for f in found if found is not None else await self.ck.check(self.g, text, doc_date):
            pos = f.pos
            key = (f.article, paragraph(text, pos)[0])
            if key in seen:  # the same article cited twice in one paragraph: its figures are already judged
                continue
            seen.add(key)
            cite = {"pos": pos, "article": f.article, "cited_as": f.cited_as, "governing_date": f.governing_date,
                    "date_source": f.date_source, "status_then": f.status, "version_then": f.version,
                    "path": f.path, "figures": []}
            cid = self.ck.num_to_cid.get(f.article)
            ps, pe = paragraph(text, pos)
            cite["sentence"] = text[ps:pe].strip()[:600]
            if cid and f.figures:
                vid_now = await self.ck.in_force_graph(self.g, cid, now)
                chain = await self.ck.chain(self.g, cid)
                v_now = next((v for v in chain if v.version_id == vid_now), None)
                quoted = [(*amount(x["quoted"]), x["quoted"]) for x in f.figures]
                nows = await self._verdicts(cid, now, quoted, v_now.text if v_now else "")
                cite["version_now"] = {"version_id": vid_now, "from": v_now.start if v_now else None}
                v_then = next((v for v in chain if f.version and v.version_id == f.version["version_id"]), None)
                then_figs = {(a, b) for a, b, _ in figures_in(v_then.text if v_then else "")}
                lapse = next((v.start for v in reversed(chain) if not v.version_id and v.start <= now), None)
                for then, nw in zip(f.figures, nows):
                    if vid_now is None:
                        nw.update(status="repealed", in_force=f"article repealed on {lapse}", since=lapse)
                    elif nw["status"] != "ok" and v_now and v_then:
                        # Read the figure the text in force states in the same sentence (the words before the
                        # figure). A parameter's label can drift between rewordings, the sentence position does
                        # not, so it wins when it is found.
                        here = same_place(v_then.text, v_now.text, then["quoted"])
                        nw["in_force"] = here or nw.get("in_force")
                        # the first later version that no longer states it there is when the document went stale
                        for v in chain:
                            if v.version_id and v.start > v_then.start and v.start <= now and \
                                    not same_figure(same_place(v_then.text, v.text, then["quoted"]), then["quoted"]):
                                nw["since"] = v.start
                                nw["changed_to"] = same_place(v_then.text, v.text, then["quoted"])
                                nw["changed_in"] = v.version_id
                                break
                    if then["status"] != "ok" and not then.get("in_force") and v_then:
                        # no parameter names it: what the text in force then said in the same sentence, read from
                        # the version that did state the quoted figure
                        holder = next((v for v in reversed(chain) if v.version_id and then["quoted"] and
                                       same_place(v.text, v.text, then["quoted"])), None)
                        if holder:
                            then["in_force"] = same_place(holder.text, v_then.text, then["quoted"])
                    if nw["status"] == "ok" and v_now:
                        # already voted, not yet in force: the graph holds versions with a later start date
                        for v in chain:
                            if v.version_id and v.start > now:
                                there = same_place(v_now.text, v.text, then["quoted"])
                                if not same_figure(there, then["quoted"]):
                                    nw.update(upcoming_on=v.start, upcoming_to=there, upcoming_in=v.version_id)
                                    break
                            elif not v.version_id and v.start > now:
                                nw.update(upcoming_on=v.start, upcoming_to="article repealed", upcoming_in=None)
                                break
                    verdict = ("current" if then["status"] in ("reported", "proposed") else "error_at_the_time" if then["status"] in ("outdated", "premature", "not_in_force_text")
                               else "stale" if nw["status"] != "ok" else "current")
                    if then["status"] == "ok":  # the quoted figure is the law's own; show it as written
                        then["in_force"] = then["quoted"]
                    if nw["status"] == "ok":
                        nw["in_force"] = then["quoted"]
                    cite["figures"].append({
                        "quoted": then["quoted"], "verdict": verdict, "then": then["status"], "now": nw["status"],
                        "parameter": then.get("parameter") or nw.get("parameter"),
                        "value_then": then.get("in_force"), "value_now": nw.get("in_force"),
                        "changed_on": (nw.get("since") or (v_now.start if v_now else None)) if verdict == "stale" else None,
                        "changed_to": nw.get("changed_to") if verdict == "stale" else None,
                        "changed_in": nw.get("changed_in") if verdict == "stale" else None,
                        "article_repealed_now": vid_now is None,
                        "upcoming_on": nw.get("upcoming_on"), "upcoming_to": nw.get("upcoming_to"),
                        "upcoming_in": nw.get("upcoming_in"),
                        "correction_then": then.get("correction") or then.get("diagnosis"),
                        "evidence_then": then.get("evidence"), "evidence_now": nw.get("evidence")})
            cite["verdict"] = ("error_at_the_time" if any(x["verdict"] == "error_at_the_time" for x in cite["figures"])
                               or f.status in ("not_in_force", "figure_mismatch") else
                               "stale" if any(x["verdict"] == "stale" for x in cite["figures"]) else
                               "current" if cite["figures"] else "no_figure")
            if f.status == "not_in_force":
                cite["verdict"] = "error_at_the_time"
                chain = await self.ck.chain(self.g, cid) if cid else []
                gone = next((v.start for v in reversed(chain) if not v.version_id and v.start <= f.governing_date), None)
                cite["note"] = (f"article {f.article} was repealed on {gone}, before the date this paragraph applies "
                                f"to ({f.governing_date}): the citation points at a text no longer in force")
                cite["repealed_on"] = gone
            out.append(cite)
        return out

    async def check(self, text: str, doc_date: str | None) -> list:
        """The checker's findings, where each figure that was right and has changed since also says so in `later`."""
        found = await self.ck.check(self.g, text, doc_date)
        judged = {(c["article"], c["pos"]): c["figures"] for c in await self.analyse(text, doc_date, found=copy.deepcopy(found))}
        for f in found:
            for x, y in zip(f.figures, judged.get((f.article, f.pos), [])):
                if x["status"] == "ok" and y["verdict"] == "stale" and y["value_now"] and y["changed_on"]:
                    x["later"] = {"to": None if y["article_repealed_now"] else y["value_now"], "on": y["changed_on"]}
                if x.get("replacement") or x.get("later"):
                    x["trail"] = await self.trail(f, x)
        return found

    async def trail(self, f, x: dict) -> list[dict]:
        """The values one figure of an article has held around a document's date, each with the day it started: the
        article's IN_FORCE versions in order, read at the place in the text where the figure stands."""
        chain = [v for v in await self.ck.chain(self.g, self.ck.num_to_cid[f.article]) if v.version_id and v.start <= today()]
        i = next((k for k, v in enumerate(chain) if v.version_id == f.version["version_id"]), None)
        want = x["in_force"] if x.get("replacement") else x["quoted"]
        if i is None:
            return []
        home, said = chain[i].text, ((x.get("evidence") or {}).get("quote") or "").strip("… ")[:80]
        near = home.find(said) if said else 0
        spots = [m for m in FIGURE.finditer(home) if same_figure(m.group(0), want)]
        if not spots:
            return []
        at = min(spots, key=lambda m: (m.start() < near, abs(m.start() - near)))

        def alone(text: str, m) -> bool:
            """Whether a figure is the only one of its kind in its sentence, and whole: "33 1/3 %" must not read as 3 %."""
            kind = norm_figure(m["num"], m["unit"])[1]
            said = sentence_at(text, m.start(), m.end())
            return text[m.start() - 1:m.start()] != "/" and len({f[0] for f in figures_in(said) if f[1] == kind}) == 1

        def value(v, step: int) -> str | None:
            m, score = place(home, v.text, at.group(0), at)
            # a sentence that sets one rate for each year does not say which one a past version applied, so stop there
            return m.group(0) if m and score >= 0.6 and alone(v.text, m) and (step > 0 or alone(home, at)) else None

        out: list[dict] = []
        for step in (-1, 1):  # back to three earlier values, then on to today
            k, seen, last = i + step, 0, at.group(0)
            start = chain[i].start
            while 0 <= k < len(chain) and seen < 3:
                got = value(chain[k], step)
                if got is None:
                    break
                if step < 0:
                    if not same_figure(got, last):
                        out.insert(0, {"value": last, "from": start})
                        seen, last = seen + 1, got
                    start = chain[k].start
                elif not same_figure(got, last):
                    out.append({"value": got, "from": chain[k].start})
                    seen, last = seen + 1, got
                k += step
            if step < 0:
                out.insert(0, {"value": last, "from": start})
        day = f.governing_date
        for k, h in enumerate(out):
            h["value"] = " ".join(h["value"].split())
            h["applies"] = h["from"] <= day and (k + 1 == len(out) or out[k + 1]["from"] > day)
        return out

    # --- ingest -----------------------------------------------------------------------------------------
    async def add(self, title: str, text: str, doc_date: str, client: str = "", kind: str = "note",
                  owner: str | None = None) -> dict:
        did = doc_id(f"{title} {owner[:8]}" if owner else title)
        cites = await self.analyse(text, doc_date)
        ent = {"id": f"document:{did}", "type": "Document", "name": title,
               "properties": {"title": title, "client": client, "date": doc_date, "kind": kind, "text": text}}
        # one CITES fact per (document, article): SelfGraph keys a relation by its endpoints and type, and an
        # article cited twice is still one dependency; each citation's detail rides in the properties
        by_art: dict[str, list[dict]] = {}
        for c in cites:
            if self.ck.num_to_cid.get(c["article"]):
                by_art.setdefault(c["article"], []).append(c)
        rels = []
        for num, cs in by_art.items():
            detail = [{"cited_as": c["cited_as"], "governing_date": c["governing_date"], "date_source": c["date_source"],
                       "verdict": c["verdict"], "version_then": (c.get("version_then") or {}).get("version_id"),
                       "version_now": (c.get("version_now") or {}).get("version_id"), "note": c.get("note"),
                       "repealed_on": c.get("repealed_on"), "sentence": c["sentence"],
                       "figures": [{k: x.get(k) for k in FIG_KEYS} for x in c["figures"]]} for c in cs]
            rels.append({"type": "CITES", "from_entity": f"document:{did}",
                         "to_entity": f"article:{self.ck.num_to_cid[num].lower()}", "event_time": doc_date,
                         "properties": {"article": num, "verdict": worst(c["verdict"] for c in cs),
                                        "governing_date": min(c["governing_date"] for c in cs),
                                        "detail": json.dumps(detail, ensure_ascii=False)},
                         "evidence": [{"quote": c["sentence"][:500]} for c in cs[:3]]})
        t0 = time.perf_counter()
        root = f"library:{owner}" if owner else LIBRARY
        lib = {"id": root, "type": "Library", "name": "Document library", "properties": {"firm": "Visitor" if owner else "Demo firm"}}
        rels.append({"type": "HOLDS", "from_entity": root, "to_entity": f"document:{did}", "event_time": doc_date})
        await self.g.insert.text(text, source_id=f"doc:{did}", event_time=doc_date, replace_source=True,
                                 facts={"entities": [lib, ent], "relations": rels})
        return {"id": did, "title": title, "client": client, "date": doc_date, "citations": cites,
                "stored": {"relations": len(rels), "seconds": round(time.perf_counter() - t0, 2)}}

    # --- read back ------------------------------------------------------------------------------------------
    async def remove(self, did: str, owner: str) -> bool:
        """Withdraw a visitor's own document: its source is retired, and its citations with it."""
        if not any(d["id"] == did for d in await self._held(f"library:{owner}", True)):
            return False
        await self.g.sources.retire(f"doc:{did}")
        return True

    async def documents(self, owner: str | None = None) -> list[dict]:
        """The demo firm's documents and, for a visitor, their own."""
        roots = [(LIBRARY, False), *([(f"library:{owner}", True)] if owner else [])]
        found = await asyncio.gather(*(self._held(root, own) for root, own in roots))
        return sorted((d for docs in found for d in docs), key=lambda d: d["date"] or "", reverse=True)

    async def _held(self, root: str, own: bool) -> list[dict]:
        """One library in one graph read: Library -HOLDS-> Document -CITES-> Article, two hops out."""
        if own and await self.g.entities.get(root) is None:
            return []
        nb = await self.g.neighbors(root, depth=2, direction="out", types=["HOLDS", "CITES"])
        ents = {n.entity.id: n.entity for n in nb.neighbors}
        cites: dict[str, list[dict]] = {}
        for r in nb.relations:
            if r.type == "CITES":
                for c in json.loads(r.properties.get("detail") or "[]"):
                    cites.setdefault(r.from_entity, []).append({"relation": r.id, "article": r.properties.get("article"), **c})
        out = []
        for r in nb.relations:
            e = ents.get(r.to_entity) if r.type == "HOLDS" else None
            if e is None:
                continue
            cs = cites.get(e.id, [])
            out.append({"id": e.id.split(":", 1)[1], "own": own, "title": e.properties.get("title", e.name),
                        "client": e.properties.get("client"), "date": e.properties.get("date"),
                        "kind": e.properties.get("kind"), "text": e.properties.get("text"), "citations": cs,
                        "counts": {v: sum(c["verdict"] == v for c in cs) for v in VERDICTS},
                        "verdict": worst(c["verdict"] for c in cs)})
        return out

    async def review(self, on: str, owner: str | None = None) -> list[dict]:
        """Every library document judged again against the law in force on `on` instead of today: what will be out
        of date that day. Read-only: nothing is stored."""
        docs = [d for d in await self.documents(owner) if d.get("text")]
        key = (on, tuple((d["id"], d["date"], hash(d["text"])) for d in docs))
        if key in self._reviews:  # the library and the law both unchanged since this date was last reviewed
            return self._reviews[key]
        judged = await asyncio.gather(*(self.analyse(d["text"], d["date"], now=on) for d in docs))
        out = [{**d, "citations": cs, "verdict": worst(c["verdict"] for c in cs),
                "counts": {v: sum(c["verdict"] == v for c in cs) for v in VERDICTS}} for d, cs in zip(docs, judged)]
        self._reviews[key] = out
        return out

    async def document(self, did: str, owner: str | None = None) -> dict | None:
        """One document: its citations, and its own text read back from the source SelfGraph stored."""
        d = next((x for x in await self.documents(owner) if x["id"] == did), None)
        if d:
            src = await self.g.sources.get(f"doc:{did}") if hasattr(self.g, "sources") else None
            d["text"] = getattr(src, "text", None) or getattr(src, "content", None)
        return d

    async def affected_by(self, num: str, owner: str | None = None) -> dict:
        """Every library document that cites an article, read backwards through CITES, with what changed since."""
        cid = self.ck.num_to_cid.get(num)
        if not cid:
            return {"article": num, "documents": []}
        nb = await self.g.neighbors(f"article:{cid.lower()}", depth=1, direction="in", types=["CITES"])
        ents = {n.entity.id: n.entity for n in nb.neighbors}
        chain = await self.ck.chain(self.g, cid)
        seen = {d["id"] for d in await self.documents(owner)}  # never another visitor's
        docs = []
        for r in nb.relations:
            d = ents.get(r.from_entity)
            if d is None or d.id.split(":", 1)[1] not in seen:
                continue
            gd = r.properties.get("governing_date") or d.properties.get("date")
            later = [{"version_id": v.version_id, "from": v.start} for v in chain if v.version_id and v.start > gd]
            docs.append({"document": d.id.split(":", 1)[1], "title": d.properties.get("title", d.name),
                         "client": d.properties.get("client"), "date": d.properties.get("date"), "governing_date": gd,
                         "verdict": r.properties.get("verdict"), "citations": json.loads(r.properties.get("detail") or "[]"),
                         "versions_since": later, "relation": r.id,
                         "evidence": [e.quote for e in (await self.g.relations.evidence(r.id, limit=3)).items]})
        return {"article": num, "cid": cid, "versions": len([v for v in chain if v.version_id]),
                "documents": sorted(docs, key=lambda x: x["governing_date"] or "")}

    async def changes(self, since: str, until: str | None = None, owner: str | None = None) -> list[dict]:
        """Articles the library cites that got a new version in (since, until], with the documents each affects."""
        until = until or today()
        cited: dict[str, list[dict]] = {}
        for d in await self.documents(owner):
            for c in d["citations"]:
                docs = cited.setdefault(c["article"], [])
                if all(x["document"] != d["id"] for x in docs):
                    docs.append({"document": d["id"], "title": d["title"], "client": d["client"],
                                 "governing_date": c["governing_date"], "verdict": c["verdict"]})
        out = []
        for num, docs in cited.items():
            cid = self.ck.num_to_cid.get(num)
            if not cid:
                continue
            chain = await self.ck.chain(self.g, cid)
            new = [v for v in chain if v.version_id and since < v.start <= until]
            # a lapse (an IN_FORCE fact with no version) is a repeal: the article stops being law that day
            gone = [v.start for v in chain if not v.version_id and since < v.start <= until]
            if new or gone:
                out.append({"article": num, "new_versions": [{"version_id": v.version_id, "from": v.start} for v in new],
                            "repealed_on": gone[-1] if gone else None, "documents": docs,
                            "latest": max([v.start for v in new] + gone)})
        return sorted(out, key=lambda x: x["latest"], reverse=True)

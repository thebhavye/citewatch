"""Citewatch: check the CGI citations in a French tax document against the law in force on the date that governs each.

For every cited article:
  1. find the governing date: the nearest date stated before the citation in the same paragraph, else the
     document's date (an explicit `as_of`), else today;
  2. read the article's version chain from the graph (SelfGraph on HydraDB, one source per article, one source
     version per Legifrance version, effective at its start date) and pick the version in force on that date;
  3. check every figure quoted near the citation (amounts, rates, durations) against that version's text;
  4. when a figure is not in that version, say which versions do contain it and when it changed, with a diff
     of the relevant passage, so the reader sees whether the document cites an old or a future text;
  5. list the court decisions that applied that exact version (Legifrance links, version-level).

Every finding carries its path: date source, version id and validity, and the passage that supports it.
"""
from __future__ import annotations

import asyncio
import difflib
import re
from dataclasses import dataclass, field

import pandas as pd

from common import DATA, BENCH_REPO, load_corpus, parse_question_date
from refs import RefFinder

LINKS = BENCH_REPO / "data" / "liens_juris_cgi.parquet"

# amounts like "60 000 €", "15 250 euros", "10 000 F", rates like "19,6 %", "5 p. 100"
_NUM = r"\d{1,3}(?:[  .]\d{3})+(?:,\d+)?|\d+(?:,\d+)?"
FIGURE = re.compile(rf"(?P<num>{_NUM})\s*(?P<unit>€|euros?|EUR|F\b|francs?|%|p\.\s*100|pour\s+cent|ans?\b|mois\b)",
                    re.IGNORECASE)
_DATES = re.compile(r"\b(?:1er|\d{1,2})\s+(?:janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|"
                    r"septembre|octobre|novembre|décembre|decembre)\s+\d{4}\b|\b\d{1,2}/\d{1,2}/\d{4}\b|"
                    r"\b\d{4}-\d{2}-\d{2}\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(?:au titre de|pour|en|revenus de|année)\s+(?:l'année\s+)?((?:19|20)\d{2})\b", re.IGNORECASE)


EVER = ("1789-01-01", "2099-12-31")  # every version the graph holds, past and voted for later


def norm_figure(num: str, unit: str) -> tuple[float, str]:
    value = float(re.sub(r"[  .]", "", num).replace(",", "."))
    u = unit.lower()
    kind = ("eur" if u.startswith(("€", "euro", "eur")) else "frf" if u.startswith(("f", "franc")) else
            "pct" if u.startswith(("%", "p", "pour")) else "years" if u.startswith("an") else "months")
    return value, kind


def figures_in(text: str) -> list[tuple[float, str, str]]:
    return [(*norm_figure(m["num"], m["unit"]), m.group(0)) for m in FIGURE.finditer(text)]


_COMMON = {"articl", "année", "années", "limite", "limité", "montan", "applic", "imposi", "impôts", "généra", "prévoi", "fixé",
           "lorsqu", "mentio", "condit", "présen"}


def _subject(text: str) -> set[str]:
    """The words that say what a passage is about, cut to six letters so singular and plural meet."""
    return {w[:6] for w in re.findall(r"[a-zà-öø-ÿœ]{5,}", text.lower())} - _COMMON


def paragraph(doc: str, pos: int) -> tuple[int, int]:
    """The bounds of the paragraph (blank-line separated) that holds pos."""
    start = doc.rfind("\n\n", 0, pos)
    end = doc.find("\n\n", pos)
    return (0 if start < 0 else start + 2), (len(doc) if end < 0 else end)


@dataclass
class Version:
    version_id: str
    num: str
    start: str
    end: str
    etat: str
    text: str


@dataclass
class Finding:
    article: str
    cited_as: str
    governing_date: str
    date_source: str
    status: str  # ok | figure_mismatch | not_in_force | unknown_article | no_figure
    version: dict | None = None
    figures: list[dict] = field(default_factory=list)
    chain: list[dict] = field(default_factory=list)
    case_law: list[str] = field(default_factory=list)
    path: list[str] = field(default_factory=list)


class Checker:
    def __init__(self, namespace: str = "cgi2", use_graph: bool = True):
        df = load_corpus()
        self.text_by_vid = dict(zip(df.id, df.texte_clean))
        self.finder = RefFinder(set(df.num))
        latest = df.sort_values("date_debut").groupby("num").tail(1)
        self.num_to_cid = dict(zip(latest.num, latest.cid))
        self.links = pd.read_parquet(LINKS, columns=["jurisprudence_id", "article_id", "type_lien"])
        self.ns, self.use_graph = namespace, use_graph
        self._df = df
        self._chains: dict[str, list[Version]] = {}

    # --- the version chain of one article, read from the graph -------------------------------------
    async def chain(self, g, cid: str) -> list[Version]:
        """The article's version chain from the graph: every IN_FORCE fact, retired ones included, each with
        the date it took effect and the date the next version retired it. Text comes from the official corpus
        by version id."""
        if cid in self._chains:
            return self._chains[cid]
        # include_invalidated alone lists current and retired facts; the valid window adds the versions that
        # start after today (laws already voted), which a default list leaves out
        page = await g.relations.list(from_entity=f"article:{cid.lower()}", type="IN_FORCE", include_invalidated=True,
                                      valid_from=EVER[0], valid_to=EVER[1], limit=500)
        out = []
        for r in page.items:
            vid = r.properties.get("version_id") or ""
            start = r.event_time.date().isoformat() if r.event_time else ""
            end = r.invalidated_at.date().isoformat() if r.invalidated_at else "2999-01-01"
            out.append(Version(vid, "", start, end, "VIGUEUR" if vid else "ABROGE", self.text_by_vid.get(vid, "")))
        out.sort(key=lambda v: (v.start, v.end))
        self._chains[cid] = out
        return out

    async def in_force_graph(self, g, cid: str, date: str) -> str | None:
        """The version id in force on date, by an as_of read of the article's IN_FORCE fact."""
        nb = await g.neighbors(f"article:{cid.lower()}", depth=1, direction="out", types=["IN_FORCE"], as_of=date)
        for r in nb.relations:
            if r.type == "IN_FORCE":
                return r.properties.get("version_id") or None
        return None

    @staticmethod
    def in_force(chain: list[Version], date: str) -> Version | None:
        live = [v for v in chain if v.start <= date < v.end or (v.start <= date and v.end == date == v.start)]
        live = [v for v in chain if v.start <= date <= v.end] if not live else live
        if not live:
            return None
        return sorted(live, key=lambda v: (v.start, v.end))[-1]

    def decisions(self, version_id: str, limit: int = 5) -> list[str]:
        ids = self.links.loc[self.links.article_id == version_id, "jurisprudence_id"].drop_duplicates()
        return ids.head(limit).tolist()


    # --- parameters, read from the graph --------------------------------------------------------------
    async def params_at(self, g, cid: str, date: str) -> dict[str, dict]:
        """The parameters article cid sets on date, each with the value in force then: one neighbors read
        as_of the date, through Article -HAS_PARAMETER-> Parameter -HAS_VALUE-> Value. Retired values are
        not returned, because supersede ended them when a later version stated another value."""
        nb = await g.neighbors(f"article:{cid.lower()}", depth=2, direction="out",
                               types=["HAS_PARAMETER", "HAS_VALUE"], as_of=date)
        ents = {n.entity.id: n.entity for n in nb.neighbors}
        out = {}
        for r in nb.relations:
            if r.type != "HAS_VALUE" or r.from_entity not in ents or r.to_entity not in ents:
                continue
            p, v = ents[r.from_entity], ents[r.to_entity]
            if v.properties.get("absent"):  # the version in force no longer states this parameter
                continue
            out[p.id] = {"parameter": p.id, "label": p.properties.get("label", p.name), "unit": p.properties.get("unit"),
                         "value": v.properties.get("value"), "display": v.properties.get("display", v.name),
                         "relation": r.id, "since": r.event_time.date().isoformat() if r.event_time else None}
        return out

    async def history(self, g, parameter: str) -> list[dict]:
        """Every value a parameter has held, oldest first, with when each started and when the next one retired it."""
        page = await g.relations.list(from_entity=parameter, type="HAS_VALUE", include_invalidated=True,
                                      valid_from=EVER[0], valid_to=EVER[1], limit=200)
        vals = await g.entities.get_many([r.to_entity for r in page.items]) if hasattr(g.entities, "get_many") else None
        byid = {e.id: e for e in (vals or [])}
        out = []
        for r in page.items:
            e = byid.get(r.to_entity) or await g.entities.get(r.to_entity)
            out.append({"value": e.properties.get("value") if e else None,
                        "display": e.properties.get("display") if e else r.to_entity,
                        "from": r.event_time.date().isoformat() if r.event_time else None,
                        "to": r.invalidated_at.date().isoformat() if r.invalidated_at else None,
                        "relation": r.id})
        return sorted(out, key=lambda h: h["from"] or "")

    async def quote(self, g, relation: str) -> dict | None:
        """The passage that states a relation, with the source version it was quoted from."""
        ev = (await g.relations.evidence(relation, limit=5)).items
        if not ev:
            return None
        e = ev[-1]
        return {"quote": e.quote, "source_id": e.source_id, "source_version": e.source_version}

    async def check_figures(self, g, cid: str, date: str, quoted: list[tuple[float, str, str]]) -> list[dict]:
        """Each quoted figure against the parameters in force on date. A figure that matches no value in
        force is looked up in every parameter's history, which says whether it is an old or a future value
        and what the value in force is."""
        now = await self.params_at(g, cid, date)
        items = []
        for val, kind, raw in quoted:
            hit = next((p for p in now.values() if p["unit"] == kind and p["value"] == val), None)
            if hit:
                items.append({"quoted": raw, "status": "ok", "parameter": hit["label"], "in_force": hit["display"],
                              "since": hit["since"], "evidence": await self.quote(g, hit["relation"])})
                continue
            item = {"quoted": raw, "status": "not_in_force_text"}
            for p in [p for p in now.values() if p["unit"] == kind]:
                past = [h for h in await self.history(g, p["parameter"]) if h["value"] == val]
                if past:
                    h = past[-1]
                    when = "an older value" if h["to"] and h["to"] <= date else "a value that only applies later"
                    item.update(status="outdated" if "older" in when else "premature", parameter=p["label"],
                                quoted_was=f"{h['display']} from {h['from']} to {h['to'] or 'now'}",
                                in_force=p["display"], since=p["since"],
                                correction=f"{raw} is {when} of “{p['label']}”; on {date} it is {p['display']}",
                                evidence=await self.quote(g, p["relation"]))
                    break
            items.append(item)
        return items

    async def article_states(self, g, cid: str, date: str, kind: str, para: str) -> dict:
        """What the article does state on date in the unit of a figure it never held. When one passage shares more
        subject words with the paragraph than any other, that passage is returned as `closest`; it is a passage to
        read, not a correction. Otherwise only the values are returned."""
        same = [p for p in (await self.params_at(g, cid, date)).values() if p["unit"] == kind]
        about, scored = _subject(para), []
        for p in same:
            q = await self.quote(g, p["relation"])
            scored.append((len(about & _subject(q["quote"])) if q else 0, p["display"], q["quote"] if q else None))
        scored.sort(key=lambda s: -s[0])
        clear = scored and scored[0][0] >= 2 and (len(scored) == 1 or scored[0][0] > scored[1][0])
        return {"article_states": list(dict.fromkeys(s[1] for s in scored)),
                "closest": {"value": scored[0][1], "quote": scored[0][2]} if clear else None}

    # --- governing date -----------------------------------------------------------------------------
    @staticmethod
    def income_tax(article: str | None) -> bool:
        """Articles 1 A to 204 N: income tax (impôt sur le revenu), Book I, Title I, Chapter I of the CGI."""
        m = re.match(r"(\d+)", article or "")
        return bool(m) and 1 <= int(m.group(1)) <= 204

    @staticmethod
    def governing_date(doc: str, pos: int, doc_date: str | None, article: str | None = None) -> tuple[str, str]:
        para_start, para_end = paragraph(doc, pos)
        before = doc[para_start:min(para_end, pos + 200)]
        dates = [m for m in _DATES.finditer(before)]
        if dates:
            d = parse_question_date(dates[-1].group(0) if dates[-1].start() < pos - para_start else dates[0].group(0))
            if d:
                return d, f"date stated in the paragraph: “{dates[-1].group(0)}”"
        years = list(_YEAR.finditer(before))
        if years:
            y = years[-1].group(1)
            about_income = (re.search(r"\brevenus?\b", before, re.IGNORECASE)
                            or re.search(rf"\brevenus\s+(?:de|perçus en)\s+{y}\b", doc[:300], re.IGNORECASE))
            if Checker.income_tax(article) and about_income and not re.search(r"\bexercices?\b", before, re.IGNORECASE):
                # income of year N is taxed in N+1, under the finance law for N+1 (barème, caps, limits revalued
                # "à compter de l'imposition des revenus de N"): read the law as it stood once that law applied
                return (f"{int(y) + 1}-06-30", f"income of {y} (stated in the paragraph) is taxed under the finance "
                                               f"law for {int(y) + 1}: read at 30 June {int(y) + 1}")
            return f"{y}-12-31", f"tax year stated in the paragraph ({y}), read at 31 December"
        if doc_date:
            return doc_date, "document date"
        return pd.Timestamp.today().strftime("%Y-%m-%d"), "no date stated: today"

    # --- one document ---------------------------------------------------------------------------------
    async def check(self, g, doc: str, doc_date: str | None = None) -> list[Finding]:
        findings = []
        for ref in self.finder.find(doc):
            cid = self.num_to_cid.get(ref.num)
            date, why = self.governing_date(doc, ref.start, doc_date, ref.num)
            f = Finding(article=ref.num, cited_as=doc[ref.start:ref.end], governing_date=date, date_source=why,
                        status="unknown_article", path=[f"citation “{doc[ref.start:ref.end]}” → "
                                                        f"article {ref.num} CGI ({cid})", f"governing date {date}: {why}"])
            if not cid:
                findings.append(f)
                continue
            chain = await self.chain(g, cid)
            f.chain = [{"version_id": v.version_id or None, "from": v.start, "to": v.end, "etat": v.etat} for v in chain]
            vid = await self.in_force_graph(g, cid, date)
            v = next((w for w in chain if w.version_id and w.version_id == vid), None) or self.in_force(chain, date)
            if v is None or not v.version_id:
                f.status = "not_in_force"
                f.path.append(f"no version of article {ref.num} in force on {date}" +
                              (f" (lapsed {v.start})" if v else ""))
                findings.append(f)
                continue
            f.version = {"version_id": v.version_id, "from": v.start, "to": v.end, "etat": v.etat}
            f.path.append(f"version in force: {v.version_id} ({v.start} → {v.end})")
            f.case_law = self.decisions(v.version_id)
            # figures quoted in the sentence(s) around the citation
            ps, pe = paragraph(doc, ref.start)
            window = doc[max(ps, ref.start - 250):min(pe, ref.end + 350)]
            quoted = figures_in(window)
            if not quoted:
                f.status = "no_figure"
                findings.append(f)
                continue
            f.figures = await self.check_figures(g, cid, date, quoted)
            f.status = "ok"
            for item in f.figures:
                if item["status"] == "ok":
                    f.path.append(f"“{item['quoted']}” = “{item['parameter']}” in force since {item['since']} "
                                  f"(graph, as_of {date})")
                    continue
                val, kind = norm_figure(*FIGURE.match(item["quoted"]).group("num", "unit"))
                if (val, kind) in {(a, b) for a, b, _ in figures_in(v.text)}:  # in the text, unnamed as a parameter
                    item.update(status="ok", in_force=item["quoted"], parameter=None)
                    f.path.append(f"“{item['quoted']}” found in the text of {v.version_id}")
                    continue
                f.status = "figure_mismatch"
                if "correction" in item:
                    f.path.append(item["correction"])
                else:  # no parameter ever held it: fall back to the text of every version
                    holders = [w for w in chain if w.version_id and (val, kind) in
                               {(a, b) for a, b, _ in figures_in(w.text)}]
                    item["found_in_versions"] = [{"version_id": w.version_id, "from": w.start, "to": w.end}
                                                 for w in holders]
                    item["diagnosis"] = self._diagnose(holders, v, date)
                    item.update(await self.article_states(g, cid, date, kind, doc[ps:pe]))
                    item["diff"] = self._diff(holders, v, val, kind)
                    f.path.append(f"“{item['quoted']}” not in {v.version_id}; " + item["diagnosis"])
            findings.append(f)
        return findings

    @staticmethod
    def _diagnose(holders: list[Version], v: Version, date: str) -> str:
        if not holders:
            return "no version of this article ever stated this figure"
        last = holders[-1]
        if last.end <= v.start:
            return f"this figure is from an older text, in force {holders[0].start} → {last.end}"
        first = holders[0]
        if first.start > date:
            return f"this figure only applies from {first.start}, after the governing date {date}"
        return f"stated by versions {', '.join(h.version_id for h in holders)}"

    @staticmethod
    def _diff(holders: list[Version], v: Version, val: float, kind: str) -> str | None:
        if not holders:
            return None
        src = holders[-1] if holders[-1].end <= v.start else holders[0]
        a, b = src.text.split(". "), v.text.split(". ")
        lines = [l for l in difflib.unified_diff(a, b, src.version_id, v.version_id, lineterm="", n=0)
                 if l.startswith(("+", "-")) and not l.startswith(("+++", "---"))]
        return "\n".join(lines[:8]) or None


async def _main(path: str, doc_date: str | None):
    import sys
    import json
    from graph import connect
    doc = open(path, encoding="utf-8").read()
    ck = Checker(sys.argv[3] if len(sys.argv) > 3 else "cgi2")
    async with connect(ck.ns) as g:
        res = await ck.check(g, doc, doc_date)
    print(json.dumps([r.__dict__ for r in res], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    import sys
    asyncio.run(_main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))

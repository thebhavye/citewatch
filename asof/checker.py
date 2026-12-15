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
from params import show
from refs import RefFinder
from wording import amount, doc_figures, french_roots, is_english, proposed, restyle

LINKS = BENCH_REPO / "data" / "liens_juris_cgi.parquet"

# amounts like "60 000 €", "15 250 euros", "10 000 F", rates like "19,6 %", "5 p. 100"
# Word and Legifrance group thousands with a space, a no-break space or a narrow one
_NUM = r"\d{1,3}(?:[ .\u00a0\u202f\u2009]\d{3})+(?:,\d+)?|\d+(?:,\d+)?"
FIGURE = re.compile(rf"(?P<num>{_NUM})\s*(?P<unit>€|euros?|EUR|F\b|francs?|%|p\.\s*100|pour\s+cent|ans?\b|mois\b)",
                    re.IGNORECASE)
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
_DATES = re.compile(r"\b(?:1er|\d{1,2})\s+(?:janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|"
                    r"septembre|octobre|novembre|décembre|decembre)\s+\d{4}\b|\b\d{1,2}/\d{1,2}/\d{4}\b|"
                    r"\b\d{4}-\d{2}-\d{2}\b|"
                    rf"\b\d{{1,2}}\s+(?:{_MONTHS})\s+\d{{4}}\b|\b(?:{_MONTHS})\s+\d{{1,2}},?\s+\d{{4}}\b", re.IGNORECASE)
_YEAR = re.compile(r"\b(?:au titre de|pour|en|revenus de|année|in|for|during|since|income of|tax year|financial year|fiscal year|year|FY)\s+"
                   r"(?:l'année\s+|the\s+)?(?:(?:tax|financial|fiscal|calendar)\s+)?(?:year\s+)?(?P<a>(?:19|20)\d{2})\b"
                   r"|\b(?P<b>(?:19|20)\d{2})\s+(?:income|earnings|salary|wages|tax year|financial year|fiscal year)\b", re.IGNORECASE)


def written_date(text: str) -> str | None:
    """A date as a document writes it, French or English, as YYYY-MM-DD."""
    m = re.search(rf"(\d{{1,2}})\s+({_MONTHS})\s+(\d{{4}})|({_MONTHS})\s+(\d{{1,2}}),?\s+(\d{{4}})", text, re.IGNORECASE)
    if not m:
        return parse_question_date(text)
    day, month, year = (m[1], m[2], m[3]) if m[1] else (m[5], m[4], m[6])
    return f"{year}-{_MONTHS.split('|').index(month.capitalize()) + 1:02d}-{int(day):02d}"


def stated_day(paras: list[str]) -> str | None:
    """The day a letter or memo gives itself: a date on a short line of its heading, such as "Paris, 5 March 2025"."""
    for line in [x for p in paras[:12] for x in p.split("\n")][:12]:
        if len(line) <= 80 and (m := _DATES.search(line)):
            return written_date(m.group(0))
    return None


EVER = ("1789-01-01", "2099-12-31")  # every version the graph holds, past and voted for later


def norm_figure(num: str, unit: str) -> tuple[float, str]:
    value = float(re.sub(r"[ .\u00a0\u202f\u2009]", "", num).replace(",", "."))
    u = unit.lower()
    kind = ("eur" if u.startswith(("€", "euro", "eur")) else "frf" if u.startswith(("f", "franc")) else
            "pct" if u.startswith(("%", "p", "pour")) else "years" if u.startswith("an") else "months")
    return value, kind


def display(properties: dict, fallback: str) -> str:
    """A Value entity as text, written from its exact value: graphs loaded earlier hold a display cut to two decimals."""
    value, unit = properties.get("value"), properties.get("unit")
    return properties.get("display", fallback) if value is None or not unit else show(value, unit)


def figures_in(text: str) -> list[tuple[float, str, str]]:
    return [(*norm_figure(m["num"], m["unit"]), m.group(0)) for m in FIGURE.finditer(text)]


_COMMON = {"articl", "année", "années", "limite", "limité", "montan", "applic", "imposi", "impôts", "généra", "prévoi", "fixé",
           "lorsqu", "mentio", "condit", "présen"}


def _subject(text: str) -> set[str]:
    """The words that say what a passage is about, cut to six letters so singular and plural meet."""
    if is_english(text):
        return french_roots(text)
    return {w[:6] for w in re.findall(r"[a-zà-öø-ÿœ]{5,}|\b(?:demi|dons|veuf)\b", text.lower())} - _COMMON


def paragraph(doc: str, pos: int) -> tuple[int, int]:
    """The bounds of the paragraph (blank-line separated) that holds pos."""
    start = doc.rfind("\n\n", 0, pos)
    end = doc.find("\n\n", pos)
    return (0 if start < 0 else start + 2), (len(doc) if end < 0 else end)


def _words(s: str) -> list[str]:
    return re.findall(r"[a-zà-ÿ]+", s.lower())


def _opening(text: str, pos: int) -> list[str]:
    """The first words of the sentence that holds pos."""
    start = max(text.rfind(". ", 0, pos), text.rfind(" ; ", 0, pos), text.rfind(" : ", 0, pos), text.rfind("\n", 0, pos))
    return _words(text[start + 1:pos])[:8]


def place(old: str, new: str, quoted: str, at: re.Match | None = None) -> tuple[re.Match | None, float]:
    """The figure the text `new` states where the text `old` stated `quoted`, and how sure the match is, 0 to 1.

    Two anchors from the old text: the last words before the figure (weighted by closeness) and the opening words
    of its sentence, which survive a rewording such as "fixé à 31 % ... 28 % ... et à 26,5 %" becoming "fixé à 25 %".
    The new text's figure of the same kind that matches either best wins.
    """
    val, kind = amount(quoted)
    at = at or next((m for m in FIGURE.finditer(old) if norm_figure(m["num"], m["unit"]) == (val, kind)), None)
    if at is None:
        return None, 0.0
    near = _words(old[max(0, at.start() - 160):at.start()])[-10:]
    opening = _opening(old, at.start())
    best, score = None, 0.0
    for m in FIGURE.finditer(new):
        if norm_figure(m["num"], m["unit"])[1] != kind:
            continue
        before = _words(new[max(0, m.start() - 160):m.start()])[-10:]
        s_near = sum((i + 1) for i, w in enumerate(near) if w in before) / (sum(range(1, len(near) + 1)) or 1)
        theirs = _opening(new, m.start())
        s_open = (sum(a == b for a, b in zip(opening, theirs)) / len(opening)) if len(opening) >= 4 else 0.0
        sc = max(s_near, s_open)
        if sc > score:
            best, score = m, sc
    return best, score


def same_place(old: str, new: str, quoted: str) -> str | None:
    """The figure `new` states in the place where `old` stated `quoted`; None below half a match."""
    m, score = place(old, new, quoted)
    return m.group(0) if m and score >= 0.5 else None


def same_figure(a: str | None, b: str | None) -> bool:
    """Whether two written figures are the same amount, however their spaces and units are typed."""
    m, n = amount(a), amount(b)
    return a == b if m is None or n is None else m == n


def meant(para: str, options: list[tuple[str, str]]) -> int | None:
    """Which of several (value, sentence of the law) a paragraph is about: the one sharing clearly more of its words.

    An article can state one figure in two places that later part ways, so an old figure can have two heirs. When the
    paragraph does not tell them apart the answer is None, and the reader is asked instead of corrected.
    """
    about = _subject(para)
    best: dict[str, tuple[int, int]] = {}
    for i, (value, sentence) in enumerate(options):
        shared = len(about & _subject(sentence))
        if value not in best or shared > best[value][0]:
            best[value] = (shared, i)
    ranked = sorted(best.values(), reverse=True)
    if not ranked:
        return None
    if len(ranked) > 1 and (ranked[0][0] < 2 or ranked[0][0] == ranked[1][0]):
        return None
    return ranked[0][1]


def sentence_at(text: str, start: int, end: int) -> str:
    """The sentence of the law around a figure, for the reader to check."""
    a = max(text.rfind(s, 0, start) + len(s) for s in (". ", " ; ", "\n") if text.rfind(s, 0, start) >= 0) \
        if any(text.rfind(s, 0, start) >= 0 for s in (". ", " ; ", "\n")) else 0
    stops = [k for k in (text.find(s, end) for s in (". ", " ; ", "\n")) if k >= 0]
    out = text[a:min(stops) if stops else len(text)].strip()
    if len(out) <= 320:
        return out
    lo = max(0, start - a - 160)
    cut = out[lo:lo + 320]
    cut = cut if not lo else cut[cut.find(" ") + 1:]
    return ("…" if lo else "") + (cut.rsplit(" ", 1)[0] + "…" if lo + 320 < len(out) else cut)


SURE = 0.85  # how close two versions' sentences must be before one's figure is offered as the correction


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
    pos: int = 0  # where the citation starts in the document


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
                         "value": v.properties.get("value"), "display": display(v.properties, v.name),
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
                        "display": display(e.properties, e.name) if e else r.to_entity,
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

    async def check_figures(self, g, cid: str, date: str, quoted: list[tuple[float, str, str]],
                            para: str = "") -> list[dict]:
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
            held = []
            for p in [p for p in now.values() if p["unit"] == kind]:
                past = [h for h in await self.history(g, p["parameter"]) if h["value"] == val]
                if past:
                    held.append((p, past[-1], await self.quote(g, p["relation"])))
            pick = 0 if held else None
            if para and len({p["value"] for p, _, _ in held}) > 1:
                pick = meant(para, [(p["display"], q["quote"] if q else p["label"]) for p, _, q in held])
            if pick is not None:
                p, h, quote = held[pick]
                older = bool(h["to"] and h["to"] <= date)
                when = "an older value" if older else "a value that only applies later"
                item.update(status="outdated" if older else "premature", parameter=p["label"],
                            quoted_was=f"{h['display']} from {h['from']} to {h['to'] or 'now'}",
                            in_force=p["display"], since=p["since"],
                            correction=f"{raw} is {when} of “{p['label']}”; on {date} it is {p['display']}",
                            evidence=quote)
            items.append(item)
        return items

    @staticmethod
    def article_states(text: str, kind: str, para: str) -> dict:
        """What the article does state, in the unit of a figure it never held, the passages that share most subject words
        with the paragraph first. When one passage is clearly the closest it is returned as `closest`: a passage to
        read, not a correction."""
        about, best = _subject(para), {}
        for m in FIGURE.finditer(text):
            value, unit = norm_figure(m["num"], m["unit"])
            if unit != kind:
                continue
            said = sentence_at(text, m.start(), m.end())
            score = len(about & _subject(said))
            if value not in best or score > best[value][0]:
                best[value] = (score, " ".join(m.group(0).split()), said)
        ranked = sorted(best.values(), key=lambda s: -s[0])
        near = [s for s in ranked if s[0] and s[0] >= ranked[0][0] - 1]
        near = near if len(near) > 1 else ranked
        clear = ranked and ranked[0][0] >= 2 and (len(ranked) == 1 or ranked[0][0] > ranked[1][0])
        return {"article_states": [s[1] for s in near[:3]], "states_more": len(ranked) > min(3, len(near)),
                "closest": {"value": ranked[0][1], "quote": ranked[0][2]} if clear else None}

    # --- governing date -----------------------------------------------------------------------------
    @staticmethod
    def income_tax(article: str | None) -> bool:
        """Articles 1 A to 204 N: income tax (impôt sur le revenu), Book I, Title I, Chapter I of the CGI, without the
        withholding at source of articles 182 A to 182 C, which follows the law of the day the income is paid."""
        m = re.match(r"(\d+)", article or "")
        return bool(m) and 1 <= int(m.group(1)) <= 204 and m.group(1) != "182"

    @staticmethod
    def governing_date(doc: str, pos: int, doc_date: str | None, article: str | None = None) -> tuple[str, str]:
        para_start, para_end = paragraph(doc, pos)
        before = doc[para_start:min(para_end, pos + 200)]
        dates = [m for m in _DATES.finditer(before)]
        if dates:
            d = written_date(dates[-1].group(0) if dates[-1].start() < pos - para_start else dates[0].group(0))
            if d:
                return d, f"date stated in the paragraph: “{dates[-1].group(0)}”"
        years = list(_YEAR.finditer(before))
        if years:
            y = years[-1]["a"] or years[-1]["b"]
            about_income = (re.search(r"\b(?:revenus?|incomes?)\b", before, re.IGNORECASE)
                            or re.search(rf"\brevenus\s+(?:de|perçus en)\s+{y}\b|\b{y} income\b|\bincome\s+(?:of|for)\s+{y}\b", doc[:400], re.IGNORECASE))
            if Checker.income_tax(article) and about_income and not re.search(r"\bexercices?\b|\b(?:financial|fiscal) years?\b", before, re.IGNORECASE):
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
                                                        f"article {ref.num} CGI ({cid})", f"governing date {date}: {why}"], pos=ref.start)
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
            quoted = doc_figures(window)
            if not quoted:
                f.status = "no_figure"
                findings.append(f)
                continue
            f.figures = await self.check_figures(g, cid, date, quoted, doc[ps:pe])
            f.status = "ok"
            for item in f.figures:
                if item["status"] == "ok":
                    f.path.append(f"“{item['quoted']}” = “{item['parameter']}” in force since {item['since']} "
                                  f"(graph, as_of {date})")
                    continue
                val, kind = amount(item["quoted"])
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
                    if self._carry(item, holders, v, date, doc[ps:pe]):
                        f.path.append(item["correction"])
                        continue
                    item.update(self.article_states(v.text, kind, doc[ps:pe]))
                    item["diff"] = self._diff(holders, v, val, kind)
                    f.path.append(f"“{item['quoted']}” not in {v.version_id}; " + item["diagnosis"])
            findings.append(f)
        return self._attribute(doc, findings)

    @staticmethod
    def _attribute(doc: str, findings: list[Finding]) -> list[Finding]:
        """Give each figure to one citation. A paragraph that cites several articles has its figures read against each
        of them; a figure belongs to the article that sets it, else to the one that once set it, else to the nearest."""
        rank, english = {"ok": 0, "outdated": 1, "premature": 1}, is_english(doc)
        owner: dict[tuple[int, str], tuple] = {}
        for i, f in enumerate(findings):
            para = paragraph(doc, f.pos)
            for x in f.figures:
                at = [m.start() for m in re.finditer(re.escape(x["quoted"]), doc[para[0]:para[1]])]
                near = min((abs(para[0] + a - f.pos) for a in at), default=0)
                key, score = (para[0], x["quoted"]), (rank.get(x["status"], 2), near, i)
                owner[key] = min(owner.get(key, score), score)
        for i, f in enumerate(findings):
            start = paragraph(doc, f.pos)[0]
            def mine(x):
                o = owner[(start, x["quoted"])][2]
                return o == i or (x["status"] == "ok" and findings[o].article != f.article)

            kept = [x for x in f.figures if mine(x)]
            if len(kept) != len(f.figures):
                f.figures = kept
                f.status = "figure_mismatch" if any(x["status"] != "ok" for x in kept) else "ok" if kept else "no_figure"
            for x in kept:
                if x["status"] in ("outdated", "premature"):
                    x["replacement"] = restyle(x["quoted"], x["in_force"], english)
        Checker._told(doc, findings)
        judged = {(paragraph(doc, f.pos)[0], f.article) for f in findings if f.figures}
        return [f for f in findings if f.figures or f.status != "no_figure"
                or (paragraph(doc, f.pos)[0], f.article) not in judged]  # a repeat of a citation already judged

    @staticmethod
    def _told(doc: str, findings: list[Finding]) -> None:
        """Set aside the figures a text reports without stating them as the law of its date: one a bill would set, and
        the old one in "raised from 38 120 € to 42 500 €", where the paragraph gives the value in force as well."""
        stated: dict[int, set] = {}
        for f in findings:
            stated.setdefault(paragraph(doc, f.pos)[0], set()).update(amount(x["quoted"]) for x in f.figures if x["status"] == "ok")
        for f in findings:
            lo, hi = paragraph(doc, f.pos)
            for x in f.figures:
                at = doc.find(x["quoted"], lo, hi)
                if x["status"] == "ok" or at < 0:
                    continue
                if x.get("replacement") and amount(x["in_force"]) in stated[lo]:
                    x["status"] = "reported"
                elif proposed(doc, at):
                    x["status"] = "proposed"
                else:
                    continue
                x.pop("replacement", None)
            if f.figures and f.status == "figure_mismatch" and all(x["status"] in ("ok", "reported", "proposed") for x in f.figures):
                f.status = "ok"

    @staticmethod
    def _carry(item: dict, holders: list[Version], v: Version, date: str, para: str) -> bool:
        """Correct a figure no parameter names from the law's own sentence: the version that stated it and the version
        in force on the date say the same thing with another figure. Only a close match counts as a correction, and
        when the article stated the figure in several places, only the one the paragraph speaks of."""
        past = [h for h in holders if h.end <= v.start]
        val, kind = amount(item["quoted"])
        heirs: list[tuple[Version, str, re.Match]] = []
        for h in past or holders:
            for at in (m for m in FIGURE.finditer(h.text) if norm_figure(m["num"], m["unit"]) == (val, kind)):
                m, score = place(h.text, v.text, item["quoted"], at)
                if m and score >= SURE and not same_figure(m.group(0), item["quoted"]):
                    heirs.append((h, sentence_at(h.text, at.start(), at.end()), m))
        pick = meant(para, [(" ".join(m.group(0).split()), said) for _, said, m in heirs])
        if pick is None:
            return False
        h, _, m = heirs[pick]
        new = " ".join(m.group(0).split())
        spans = [g for g, _, n in heirs if same_figure(n.group(0), new)]
        when = "an older value" if past else "a value that only applies later"
        item.update(status="outdated" if past else "premature", in_force=new, since=v.start,
                    quoted_was=f"{item['quoted']} from {spans[0].start} to {spans[-1].end}",
                    correction=f"{item['quoted']} is {when}; on {date} the same sentence states {new}",
                    evidence={"quote": sentence_at(v.text, m.start(), m.end()), "source_id": v.version_id, "source_version": None})
        return True

    @staticmethod
    def _diagnose(holders: list[Version], v: Version, date: str) -> str:
        if not holders:
            return "no version of this article ever stated this figure"
        last = holders[-1]
        if last.end <= v.start:
            return f"this figure is from an older text, in force from {holders[0].start} to {last.end}"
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

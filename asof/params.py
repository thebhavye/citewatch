"""The figures a version of an article sets (amounts, rates, durations), as graph parameters with one value each.

A parameter is what a figure measures in its article: its label is the content words that introduce it in its
sentence ("plafond revenus nets autres categories"), so the same parameter keeps the same id across versions while
its value changes. Each version states `Parameter -HAS_VALUE-> Value` with the sentence as evidence; the schema caps
HAS_VALUE at one per parameter and the graph runs with contradiction="supersede", so a new value retires the old one
from the new version's start date, and an as_of read returns the value in force with the passage that says so.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

_NUM = r"\d{1,3}(?:[  .]\d{3})+(?:,\d+)?|\d+(?:,\d+)?"
FIGURE = re.compile(rf"(?P<num>{_NUM})\s*(?P<unit>€|euros?\b|EUR\b|F\b|francs?\b|%|p\.\s*100\b|pour\s+cent\b|ans\b|mois\b)",
                    re.IGNORECASE)
_SENT = re.compile(r"[^.;:\n]*(?:\.(?=\d)[^.;:\n]*)*[.;:\n]?")
_WORD = re.compile(r"[a-zà-ÿœ]+", re.IGNORECASE)
STOP = set("""le la les l un une des du de d au aux a à et ou en dans par pour sur sous avec sans ce cette ces
qui que qu dont il elle ils elles est sont être été son sa ses leur leurs se s ne pas plus moins lorsque lorsqu
si y n entre ainsi tout toute tous toutes même autre autres cas article articles code général impôts cgi
montant somme limite""".split())

UNITS = {"eur": "€", "frf": "F", "pct": "%", "years": "ans", "months": "mois"}


def unit_kind(unit: str) -> str:
    u = unit.lower()
    return ("eur" if u.startswith(("€", "euro", "eur")) else "frf" if u.startswith(("f", "franc")) else
            "pct" if u.startswith(("%", "p", "pour")) else "years" if u.startswith("an") else "months")


def number(raw: str) -> float:
    return float(re.sub(r"[  .]", "", raw).replace(",", "."))


def fold(word: str) -> str:
    w = unicodedata.normalize("NFKD", word.lower()).encode("ascii", "ignore").decode()
    return w[:-1] if len(w) > 4 and w.endswith("s") else w


def show(value: float, kind: str) -> str:
    """A value as the law writes it, every decimal kept: 1,531 %, never 1,53 %."""
    v = f"{value:,.6f}".rstrip("0").rstrip(".").replace(",", " ").replace(".", ",")
    return f"{v} {UNITS[kind]}"


@dataclass
class Figure:
    value: float
    kind: str
    raw: str
    label: str        # the words that introduce the figure
    key: str          # stable parameter key within the article
    sentence: str     # the sentence that states it, verbatim from the text
    phrase: str = ""  # the words just before the figure, verbatim, for people to read


def label_words(before: str, n: int = 5) -> list[str]:
    words = [fold(w) for w in _WORD.findall(before)]
    return [w for w in words if w not in STOP and len(w) > 2][-n:]


def figures(text: str) -> list[Figure]:
    """Every figure in a version's text, with a label and a key that stay the same while only its value changes."""
    out, seen = [], {}
    for sm in _SENT.finditer(text):
        sentence = sm.group(0).strip()
        if not sentence:
            continue
        for m in FIGURE.finditer(sentence):
            kind = unit_kind(m["unit"])
            words = label_words(sentence[:m.start()])
            if len(words) < 2:  # too little wording before it: name it by the words that follow instead
                words = words + label_words(" ".join(sentence[m.end():].split()[:8]), 4)[:4]
            label = " ".join(words) or "sans libellé"
            key = f"{label}|{kind}"
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:  # the same wording twice in one version: number them in order
                key = f"{key}|{seen[key]}"
            phrase = " ".join(sentence[:m.start()].split()[-9:]).strip(" ,;:(")
            out.append(Figure(number(m["num"]), kind, m.group(0), label, key, sentence, phrase))
    return out


def param_id(cid: str, key: str) -> str:
    return f"parameter:{cid.lower()}-{hashlib.sha1(key.encode()).hexdigest()[:12]}"


def version_param_facts(cid: str, num: str, text: str) -> tuple[list[dict], list[dict]]:
    """Entities and relations for the parameters one version states: Article -HAS_PARAMETER-> Parameter
    -HAS_VALUE-> Value, each value entity private to its parameter so no entity collects every version's evidence."""
    ents, rels, art = [], [], f"article:{cid.lower()}"
    for f in figures(text):
        pid = param_id(cid, f.key)
        vid = f"value:{pid.split(':', 1)[1]}-{f.value:g}{f.kind}"
        ents.append({"type": "Parameter", "name": f"Article {num} CGI : {f.label} ({UNITS[f.kind]})", "id": pid,
                     "properties": {"article": num, "cid": cid, "label": f.label, "unit": f.kind}})
        ents.append({"type": "Value", "name": f"{show(f.value, f.kind)} ({f.label})", "id": vid,
                     "properties": {"value": f.value, "unit": f.kind, "display": show(f.value, f.kind)}})
        quote = f.sentence[:500]
        rels.append({"from_entity": art, "type": "HAS_PARAMETER", "to_entity": pid, "evidence": [{"quote": quote}]})
        rels.append({"from_entity": pid, "type": "HAS_VALUE", "to_entity": vid, "evidence": [{"quote": quote}]})
    return ents, rels


SCHEMA = {
    "entities": [
        {"name": "Article", "synonyms": ["article", "texte"],
         "properties": [{"name": "num", "type": "string"}, {"name": "cid", "type": "string"}]},
        {"name": "Parameter", "synonyms": ["plafond", "seuil", "taux", "abattement", "limite", "montant", "durée"],
         "properties": [{"name": "article", "type": "string"}, {"name": "cid", "type": "string"},
                        {"name": "label", "type": "string"}, {"name": "unit", "type": "string"}]},
        {"name": "Value", "properties": [{"name": "value", "type": "float"}, {"name": "unit", "type": "string"},
                                         {"name": "display", "type": "string"}]},
        {"name": "Version", "synonyms": ["version", "rédaction"],
         "properties": [{"name": "version_id", "type": "string"}, {"name": "from", "type": "string"},
                        {"name": "to", "type": "string"}, {"name": "etat", "type": "string"},
                        {"name": "num", "type": "string"}]},
        {"name": "Decision", "synonyms": ["arrêt", "jugement", "jurisprudence", "décision"],
         "properties": [{"name": "version_id", "type": "string"}]},
        {"name": "Document", "synonyms": ["note", "memo", "consultation", "courrier", "modèle"],
         "properties": [{"name": "title", "type": "string"}, {"name": "client", "type": "string"},
                        {"name": "date", "type": "string"}, {"name": "kind", "type": "string"},
                        {"name": "text", "type": "string"}]},
        {"name": "Library", "properties": [{"name": "firm", "type": "string"}]},
    ],
    "relations": [
        {"type": "REFERS_TO", "from": {"types": ["Article"]}, "to": {"types": ["Article"]}},
        {"type": "HAS_PARAMETER", "from": {"types": ["Article"]}, "to": {"types": ["Parameter"], "max_count": 1}},
        {"type": "HAS_VALUE", "from": {"types": ["Parameter"], "max_count": 1}, "to": {"types": ["Value"]}},
        {"type": "IN_FORCE", "from": {"types": ["Article"], "max_count": 1}, "to": {"types": ["Version"]}},
        {"type": "APPLIES", "from": {"types": ["Decision"]}, "to": {"types": ["Article"]}},
        {"type": "CITES", "from": {"types": ["Document"]}, "to": {"types": ["Article"]}},
        {"type": "HOLDS", "from": {"types": ["Library"]}, "to": {"types": ["Document"]}},
    ],
}


if __name__ == "__main__":
    import sys
    from common import load_corpus
    df = load_corpus()
    s = df[df.num == (sys.argv[1] if len(sys.argv) > 1 else "50-0")].sort_values("date_debut")
    for r in s.itertuples():
        fs = figures(r.texte_clean)
        print(r.date_debut.date(), len(fs), "|", "; ".join(f"{f.label} = {f.raw}" for f in fs[:4]))


def article_param_facts(cid: str, num: str, versions: list[dict]) -> dict:
    """One insert.facts payload with the whole value history of every parameter article cid sets.

    versions: the article's versions oldest first, each {"text", "start", "end", "version_id"}; a version
    whose version_id is None is a lapse (the article is not in force). For each parameter, consecutive versions
    stating the same value make one run, written as one HAS_VALUE relation with event_time = the run's start;
    a version that no longer states the parameter starts a run of the "not stated" value. With HAS_VALUE capped
    at one per parameter and contradiction="supersede", each run retires the one before it at its start date,
    so an as_of read returns the value in force then, and relations.list(include_invalidated=True) the history.
    """
    art = f"article:{cid.lower()}"
    states: dict[str, list] = {}     # key -> per-version Figure or None
    first: dict[str, Figure] = {}
    for i, v in enumerate(versions):
        figs = {f.key: f for f in figures(v["text"])} if v["version_id"] else {}
        for k, f in figs.items():
            states.setdefault(k, [None] * len(versions))[i] = f
            first.setdefault(k, f)
        for k in states:
            if k not in figs:
                states[k][i] = None
    ents, rels = [], []
    for key, per in states.items():
        f0 = first[key]
        pid = param_id(cid, key)
        last = next(f for f in reversed(per) if f)
        ents.append({"type": "Parameter", "name": f"Article {num} CGI : {last.phrase or last.label} ({UNITS[last.kind]})",
                     "id": pid, "properties": {"article": num, "cid": cid, "label": last.phrase or last.label,
                                               "unit": f0.kind}})
        start = next(i for i, f in enumerate(per) if f)
        rels.append({"from_entity": art, "type": "HAS_PARAMETER", "to_entity": pid,
                     "event_time": versions[start]["start"], "evidence": [{"source_id": f"cgi:{cid}", "quote": f0.sentence[:500]}]})
        run_val, run_start = object(), None
        runs = []
        for i in range(start, len(per)):
            val = (per[i].value, per[i].kind) if per[i] else None
            if val != run_val:
                runs.append((i, per[i]))
                run_val = val
        for n, (i, f) in enumerate(runs):
            end_i = runs[n + 1][0] - 1 if n + 1 < len(runs) else len(versions) - 1
            if f:
                vid = f"value:{pid.split(':', 1)[1]}-{f.value:g}{f.kind}"
                ents.append({"type": "Value", "name": f"{show(f.value, f.kind)}", "id": vid,
                             "properties": {"value": f.value, "unit": f.kind, "display": show(f.value, f.kind)}})
                props = {"version_id": versions[i]["version_id"], "last_version_id": versions[end_i]["version_id"],
                         "quote": f.sentence[:500], "from": versions[i]["start"]}
                ev = [{"source_id": f"cgi:{cid}", "quote": f.sentence[:500]}]
            else:
                vid = f"value:{pid.split(':', 1)[1]}-absent"
                ents.append({"type": "Value", "name": "plus mentionné", "id": vid,
                             "properties": {"absent": True, "unit": f0.kind, "display": "plus mentionné"}})
                props, ev = {"version_id": versions[i]["version_id"], "from": versions[i]["start"]}, []
            rel = {"id": f"relation:hv-{pid.split(':', 1)[1]}-{versions[i]['start']}-{i}", "from_entity": pid, "type": "HAS_VALUE",
                   "to_entity": vid, "event_time": versions[i]["start"], "properties": props}
            if ev:
                rel["evidence"] = ev
            rels.append(rel)
    return {"entities": ents, "relations": rels}

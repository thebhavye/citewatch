"""Reading a document's own words: memos on French tax are written in French and, in international firms, in English.

The law is always French. A document can write the same figure as "1 678 €" or "€1,678", a rate as "26,5 %" or "26.5%",
a year as "revenus de 2017" or "2017 income". This module reads both, writes a corrected figure back the way the
document writes its own, and maps English tax terms to the words the French text uses, so a paragraph can be compared
with the sentence of the law it is about.
"""
from __future__ import annotations

import re

_SPACE = "[ .\u00a0\u202f\u2009]"
_NUM = rf"[1-9]\d{{0,2}}(?:,\d{{3}})+(?:\.\d+)?|\d{{1,3}}(?:{_SPACE}\d{{3}})+(?:,\d+)?|\d+(?:[.,]\d+)?"
_SCALE = r"[ \u00a0\u202f]?(?:billions?|millions?|milliards?|bn|m)\b"  # "€1.5 billion" is not €1.5, and the code writes such sums out
DOC_FIGURE = re.compile(
    r"(?P<sign>€|\bEUR)[ \u00a0\u202f]?(?P<after>[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\d.,]*\d)"
    rf"(?!{_SCALE})"
    rf"|(?P<num>{_NUM})\s*(?P<unit>€|euros?|EUR|F\b|francs?|%|p\.\s*100|pour\s+cent|per\s?cent|ans?\b|mois\b|years?\b|months?\b)",
    re.IGNORECASE)


def kind_of(unit: str) -> str:
    u = unit.lower()
    return ("eur" if u.startswith(("€", "eur")) else "frf" if u.startswith("f") else
            "pct" if u.startswith(("%", "p")) else "years" if u.startswith(("an", "y")) else "months")


def amount_of(m: re.Match) -> tuple[float, str]:
    """The value and the kind of a figure found by DOC_FIGURE."""
    if m["sign"]:
        return float(m["after"].replace(",", "")), "eur"
    num, kind = m["num"], kind_of(m["unit"])
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?", num) and (kind in ("eur", "frf") or num.count(",") > 1):
        return float(num.replace(",", "")), kind  # "1,678 euros"
    if re.fullmatch(r"\d+\.\d+", num) and (kind not in ("eur", "frf") or not re.fullmatch(r"\d{1,3}\.\d{3}", num)):
        return float(num), kind  # "26.5%"; "1.678 €" is a French thousand
    return float(re.sub(_SPACE, "", num).replace(",", ".")), kind


def amount(written: str | None) -> tuple[float, str] | None:
    m = DOC_FIGURE.match(written or "")
    return amount_of(m) if m else None


def doc_figures(text: str) -> list[tuple[float, str, str]]:
    return [(*amount_of(m), m.group(0)) for m in DOC_FIGURE.finditer(text)]


_PROPOSED = re.compile(r"\b(?:would|proposed|proposes|proposal|bill provides|if adopted|serai(?:t|ent)|porterait|passerait|fixerait|"
                       r"\w+erai(?:t|ent)|propose|proposé\w*|projet de loi)\b", re.IGNORECASE)


def proposed(text: str, at: int) -> bool:
    """Whether the sentence around a figure speaks of a rule that is only proposed, not of the law."""
    a = max(text.rfind(s, 0, at) for s in (". ", "; ", "\n"))
    ends = [k for k in (text.find(s, at) for s in (". ", "; ", "\n")) if k >= 0]
    return bool(_PROPOSED.search(text[a + 1:min(ends) if ends else len(text)]))


def is_english(text: str) -> bool:
    en = len(re.findall(r"\b(?:the|of|and|is|for|to|by|are|under|with)\b", text, re.IGNORECASE))
    return en > len(re.findall(r"\b(?:le|la|les|des|du|de|et|est|pour|une?|au)\b", text, re.IGNORECASE))


def _english_number(value: float) -> str:
    whole, _, rest = f"{value:.6f}".rstrip("0").partition(".")
    return f"{int(whole):,}" + (f".{rest}" if rest else "")


def in_english(value: str | None) -> str | None:
    """A value of the graph ("1 791 €", "26,5 %") as an English reader writes it ("€1,791", "26.5%")."""
    got = amount(value)
    if got is None:
        return value
    n = _english_number(got[0])
    return {"eur": f"€{n}", "pct": f"{n}%", "frf": f"FRF {n}", "years": f"{n} year{'' if got[0] == 1 else 's'}",
            "months": f"{n} month{'' if got[0] == 1 else 's'}"}[got[1]]


def restyle(quoted: str, value: str, english: bool = False) -> str | None:
    """A value from the graph written the way the document writes its figures: same digit grouping, same unit."""
    old, new = DOC_FIGURE.match(quoted), amount(value)
    if not old or not new:
        return None
    if old["sign"]:
        return quoted[:old.start("after")] + _english_number(new[0])
    num, tail = old["num"], quoted[old.end("num"):]
    if re.search(r"\d,\d{3}(?!\d)", num) and old["unit"] and amount_of(old)[0] >= 1000 or (
            kind_of(old["unit"]) == "pct" and ("." in num or (english and "," not in num))):
        return _english_number(new[0]) + tail
    gap = re.search(r"\d([ .\u00a0\u202f\u2009])\d{3}", num)
    sep = gap.group(1) if gap else ("," if english else " ") if len(re.sub(r"\D.*", "", num)) < 4 else ""
    whole, _, rest = f"{new[0]:.6f}".rstrip("0").partition(".")
    return f"{int(whole):,}".replace(",", sep) + (("." if english and not gap else ",") + rest if rest else "") + tail


# English tax terms and the French words, cut to six letters, that the law uses for them
TERMS = {
    r"family quotient": "quotie famili", r"half[- ]shares?": "demi", r"quarter[- ]shares?": "quart",
    r"donations?|gifts?|contributions? to": "dons versem", r"(?:people|persons|those) in (?:difficulty|need|hardship)": "person diffic",
    r"meals?": "repas", r"charit\w+|aid organi[sz]ations?": "organi", r"tax (?:reduction|relief)": "réduct", r"tax credits?": "crédit",
    r"(?:business|professional|employment|work)[- ](?:related )?expenses?": "frais profes", r"flat[- ]rate|standard": "forfai normal",
    r"deduct\w+": "déduct", r"employees?|salar\w+|wages?": "salari traite salair", r"withh\w+": "retenu source",
    r"non[- ]residents?": "domici france", r"farm\w*|agricultur\w+": "agrico exploi", r"loss(?:es)?": "défici", r"overall income|total income": "revenu global",
    r"other sources": "source", r"corporat\w+ (?:income )?tax|corporation tax": "sociét", r"financial years?|fiscal years?|accounting periods?": "exerci",
    r"parent compan\w+|participation exemption": "mères filial", r"share capital|capital": "capita", r"value added tax|VAT": "valeur ajouté",
    r"added value": "valeur ajouté", r"cap(?:ped|s)?\b|ceilings?": "plafon excéde", r"exceed\w*|above": "excéde", r"threshold": "seuil montan",
    r"home|household help|domestic": "domici emploi", r"child(?:ren)?|dependants?|dependents?": "enfant charge", r"single|unmarried": "célibat",
    r"divorced": "divorc", r"widow\w*": "veuf", r"penalt\w+|surcharges?": "majora", r"deliberate|wil?lful": "délibé", r"fraud\w*": "fraudu",
    r"late payment": "retard", r"interest": "intérê", r"rents?|rental": "loyers loués", r"propert\w+|real estate": "immobi", r"inherit\w+|estate": "succes",
    r"shares?|securities": "titres", r"exempt\w*": "exonér", r"turnover": "chiffr affair", r"pensions?": "pensio", r"retire\w+": "retrai",
}
_TERMS = [(re.compile(rf"\b(?:{k})", re.IGNORECASE), set(v.split())) for k, v in TERMS.items()]


def french_roots(text: str) -> set[str]:
    """The French roots an English paragraph stands for, so it can be compared with a sentence of the law."""
    return set().union(*(v for k, v in _TERMS if k.search(text)), set())

"""The law's sentence in English, beside the official French, for a reader who does not read French.

Only text of the law is sent to the model, never a word of the document under review. A translation is never a source: it is labelled as one wherever it shows, and the French text and its Legifrance link
stay next to it. It is also checked. A translation that does not carry exactly the figures of the French sentence is
thrown away, and the reader sees the French alone. Accepted ones are kept in translations.json, so a sentence is
translated once and the demo needs no API key.
"""
from __future__ import annotations

import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from wording import doc_figures

KEPT = Path(__file__).parent / "translations.json"
PROMPT = ("Below is a sentence of the French tax code. Return JSON with two strings. "
          "\"english\": an exact legal English translation that keeps every article number, every condition and every figure, "
          "with amounts written as €1,791 and rates as 26.5%. "
          "\"plain\": one short, concrete sentence, under 25 words, that tells someone with no tax knowledge what this rule limits or "
          "sets, for whom, and for what. Name the thing itself (for example: the flat deduction every employee gets for work "
          "expenses). No figures, no article numbers, no advice, and never just 'this rule sets a limit'.\n\n")
_lock = threading.Lock()
_kept: dict[str, dict] | None = None


def _load() -> dict[str, dict]:
    global _kept
    if _kept is None:
        _kept = json.loads(KEPT.read_text(encoding="utf-8")) if KEPT.exists() else {}
    return _kept


def faithful(french: str, english: str) -> bool:
    """Whether a translation states the same figures as the sentence it translates, no more and no fewer."""
    return sorted(x[:2] for x in doc_figures(french)) == sorted(x[:2] for x in doc_figures(english))


def english(sentence: str) -> str | None:
    """The sentence in English, or None when there is no faithful translation."""
    return (explain(sentence) or {}).get("english")


def explain(sentence: str, around: str = "") -> dict | None:
    """The sentence in English, with one plain sentence on what the rule is about: {"english", "plain"}.
    `around` is the text of the law the sentence stands in, so the plain sentence can name what it is about."""
    sentence = sentence.strip()
    if hit := _load().get(sentence):
        return hit
    if not os.environ.get("GEMINI_API_KEY"):
        return None
    from common import GEN_MODEL, gclient
    from google.genai import types
    try:
        r = gclient().models.generate_content(model=GEN_MODEL, contents=PROMPT + "Sentence:\n" + sentence + (f"\n\nIt stands in this passage of the law, for context only:\n{around}" if around else ""),
                                              config=types.GenerateContentConfig(temperature=0.0, response_mime_type="application/json"))
        got = json.loads(r.text or "{}")
    except Exception as exc:  # noqa: BLE001  quota or network: the French text stands alone
        print(f"no translation: {str(exc)[:120]}", flush=True)
        return None
    told, plain = (str(got.get(k) or "").strip().strip("\"“”") for k in ("english", "plain"))
    if not told or not faithful(sentence, told):
        return None
    out = {"english": told, "plain": "" if re.search(r"\d|hundred|thousand|million|per ?cent", plain, re.IGNORECASE) else plain}
    with _lock:
        _load()[sentence] = out
        KEPT.write_text(json.dumps(_load(), ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return out


def all_english(sentences: list[str], around: dict[str, str] | None = None) -> dict[str, dict]:
    """The explanations that exist or could be made, by French sentence, a few at a time."""
    todo = list(dict.fromkeys(s.strip() for s in sentences if s and s.strip()))[:40]
    if any(s not in _load() for s in todo) and os.environ.get("GEMINI_API_KEY"):
        from common import gclient
        gclient()  # one client, made before the threads share it
    with ThreadPoolExecutor(6) as pool:
        return {s: e for s, e in zip(todo, pool.map(lambda s: explain(s, (around or {}).get(s, "")), todo)) if e}

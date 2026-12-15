"""Citewatch answers: a question about the French tax code, read as the law stood on a date, with its path and sources.

    ask(question, date=None)
      1. date      the date the question names, else the date given, else today
      2. retrieve  GraphRetriever: articles (named, parameter index, chunk index), then the version of each in
                   force on that date by an as_of read of the graph, plus the top article's citations
      3. answer    one LLM call over the in-force text of those versions, told to cite sources as [n]
      4. verify    the answer is checked like any document: every article it cites and every figure near it
                   against the graph as_of the date (Checker), so an outdated or premature figure comes back
                   with the value in force and the passage that states it; and every [n] against its source
                   (SelfGraph check_citations)

Everything the reader needs to trust the answer is in the result: the date and why, each source with its version
id, validity window and Legifrance link, the graph relations walked, the checks, the cost and the latency.

CLI: python answer.py "question" [YYYY-MM-DD]
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import date as _date

from selfgraph import check_citations

from checker import Checker, written_date
from common import GEN_MODEL, GEN_PRICE, gclient, load_corpus, parse_question_date, query_window, _retry
from graph_retriever import GraphRetriever
from wording import is_english

LEGIFRANCE = "https://www.legifrance.gouv.fr/codes/article_lc/{}"
PER_SOURCE = 6000

SYSTEM = ("Tu es un assistant de recherche fiscale pour des professionnels. Tu réponds uniquement à partir des "
          "sources numérotées fournies, qui sont les textes du Code général des impôts en vigueur à la date indiquée. "
          "Chaque phrase de ta réponse se termine par la ou les sources qui la fondent, sous la forme [n]. "
          "Cite l'article (« article 156 du CGI ») et la valeur chiffrée exacte telle qu'elle figure dans la source. "
          "Si les sources ne permettent pas de répondre, dis-le sans inventer.")


ENGLISH = (" La question est en anglais : réponds en anglais. Écris les montants comme €1,791 et les taux comme 26.5%, et "
           "cite les articles sous la forme « article 197 of the French Tax Code ».")


class AsOf:
    def __init__(self, namespace: str = "cgi4"):
        df = load_corpus()
        self.text = dict(zip(df.id, df.texte_clean))
        self.end = {r.id: (str(r.date_fin.date()) if r.date_fin is not None and str(r.date_fin) != "NaT" else None)
                    for r in df.itertuples()}
        self.gr = GraphRetriever(namespace, params="off")  # the scored headline configuration; the index scored lower
        self.checker = Checker(namespace)
        self.checker._df = df

    # --- 1-2: date and sources ----------------------------------------------------------------------
    def sources(self, question: str, when: str) -> tuple[list[dict], dict]:
        r = self.gr.retrieve(question, when, k=5)
        out = []
        for n, a in enumerate(r["path"]["articles"], 1):
            vid = a["version_id"]
            out.append({"n": n, "num": a["num"], "cid": a["cid"], "version_id": vid, "in_force_from": a["since"],
                        "in_force_to": self.end.get(vid), "via": a["via"], "graph_relation": a["relation"],
                        "url": LEGIFRANCE.format(vid), "text": query_window(self.text.get(vid, ""), question, PER_SOURCE)})
        return out, r["path"]

    # --- 3: answer ---------------------------------------------------------------------------------------
    @staticmethod
    def generate(question: str, when: str, sources: list[dict]) -> dict:
        from google.genai import types
        blocks = "\n\n".join(f"[{s['n']}] Article {s['num']} du CGI, version {s['version_id']} "
                             f"(en vigueur du {s['in_force_from']} au {s['in_force_to'] or 'aujourd’hui'})\n{s['text']}"
                             for s in sources)
        prompt = f"Date de référence : {when}\n\nSources :\n{blocks}\n\nQuestion : {question}"
        t = {}

        def call():
            t0 = time.perf_counter()
            out = gclient().models.generate_content(model=GEN_MODEL, contents=prompt, config=types.GenerateContentConfig(
                system_instruction=SYSTEM + (ENGLISH if is_english(question) else ""), temperature=0.0))
            t["s"] = time.perf_counter() - t0
            return out
        r = _retry(call, tries=1)  # a reader is waiting: without the model the app shows the law itself
        u = r.usage_metadata
        tin, tout = u.prompt_token_count or 0, u.candidates_token_count or 0
        return {"text": (r.text or "").strip(), "in_tokens": tin, "out_tokens": tout,
                "cost_usd": (tin * GEN_PRICE[0] + tout * GEN_PRICE[1]) / 1e6, "seconds": t["s"]}

    # --- 4: verify ---------------------------------------------------------------------------------------
    def verify(self, answer: str, when: str, sources: list[dict]) -> dict:
        findings = self.gr._call(self.checker.check(self.gr.g, answer, when))
        cited_nums = {s["num"] for s in sources if f"[{s['n']}]" in answer}
        figures = []
        for f in findings:
            for item in f.figures:
                figures.append({"article": f.article, "quoted": item["quoted"], "status": item["status"],
                                "in_force": item.get("in_force"), "correction": item.get("correction"),
                                "evidence": item.get("evidence"), "parameter": item.get("parameter")})
        articles = [{"article": f.article, "status": f.status, "version": f.version, "path": f.path,
                     "cited_in_sources": f.article in {s["num"] for s in sources}} for f in findings]
        evidence = [{"n": s["n"], "kind": "passage", "id": s["version_id"], "text": self.text.get(s["version_id"], "")}
                    for s in sources]
        cc = check_citations(answer, evidence)
        if is_english(answer):  # its words are a translation of the sources; its figures and its markers are still checked
            cc.unsupported = []
        bad = [x for x in figures if x["status"] in ("outdated", "premature", "not_in_force_text")]
        return {"verdict": "verified" if figures and not bad else "check" if bad else "no_figure",
                "figures": figures, "articles": articles, "sources_cited": sorted(cited_nums),
                "citations": {"unknown": cc.unknown, "uncited": cc.uncited,
                              "unsupported": [{"sentence": u.sentence, "missing": u.missing} for u in cc.unsupported]}}

    def ask(self, question: str, when: str | None = None, write: bool = True) -> dict:
        t0 = time.perf_counter()
        stated = parse_question_date(question) or written_date(question)
        when, why = ((stated, "stated in the question") if stated else (when, "chosen by the user") if when else
                     (_date.today().isoformat(), "no date given: today"))
        sources, path = self.sources(question, when)
        t1 = time.perf_counter()
        try:
            if not write:
                raise RuntimeError("the hourly limit of written answers is reached")
            gen = self.generate(question, when, sources)
        except Exception as exc:  # noqa: BLE001  quota, network: the law read from the graph is still the answer's base
            print(f"no written answer: {str(exc)[:160]}", flush=True)
            gen = {"text": "", "in_tokens": 0, "out_tokens": 0, "cost_usd": 0.0}
        t2 = time.perf_counter()
        check = self.verify(gen["text"], when, sources)
        t3 = time.perf_counter()
        for s in sources:
            s["excerpt"] = query_window(s.pop("text"), question, 900)
        return {"question": question, "date": when, "date_source": why, "answer": gen["text"], "sources": sources,
                "verification": check, "path": path,
                "cost_usd": round(gen["cost_usd"], 6), "tokens": {"in": gen["in_tokens"], "out": gen["out_tokens"]},
                "seconds": {"retrieve": round(t1 - t0, 2), "generate": round(t2 - t1, 2), "verify": round(t3 - t2, 2),
                            "total": round(t3 - t0, 2)}}

    def close(self):
        self.gr.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    a = AsOf()
    print(json.dumps(a.ask(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None), ensure_ascii=False, indent=1,
                     default=str))
    a.close()

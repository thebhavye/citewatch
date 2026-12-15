"""A demo document library for a fictional tax firm, and the command that loads it into the graph.

The firm, its clients and the memos are invented. Every article number and every figure is real: each one is the
value the official CGI text stated on the date the paragraph applies to, read from the graph, except the four
mistakes planted on purpose (marked below), which the check must catch. Income of year N is read under the finance
law for N+1 (Checker.governing_date), as French practice does.

    python demo_library.py            # analyse and store every document (dated sources + CITES facts)
    python demo_library.py --dry-run  # analyse only, print the verdicts
"""
from __future__ import annotations

import argparse
import json
import time

DOCS = [
    {"title": "Advice on charitable donations", "client": "Mr and Mrs Arnaud", "date": "2018-02-12", "kind": "advice",
     "text": """Tax relief on donations, 2017 income

You asked how your donations made in 2017 will be treated. Donations give a tax reduction of 66% of their amount, within a limit of 20% of taxable income (article 200 of the French Tax Code).

Donations made in 2017 to organisations helping people in hardship qualify for a higher rate of 75%, up to €531 (article 200 of the French Tax Code).
"""},
    {"title": "Note on employment expenses", "client": "Mr Barreau", "date": "2018-03-20", "kind": "note",
     "text": """Flat-rate deduction for employment expenses, 2017 income

For the taxation of 2017 income, the flat-rate deduction of 10% for professional expenses is capped at €12,183 per employee (article 83 of the French Tax Code).
"""},  # planted mistake: 12 183 € is the cap for 2016 income; 2017 income is taxed with 12 305 € (copied last year's figure)
    {"title": "Note on the family quotient", "client": "Mr Durand", "date": "2015-03-02", "kind": "note",
     "text": """Family quotient, 2014 income

For the taxation of 2014 income, the benefit of the family quotient is capped at €1,508 per half-share (article 197 of the French Tax Code).
"""},
    {"title": "Advice on farm losses", "client": "Tilleuls Farm", "date": "2015-03-10", "kind": "advice",
     "text": """Offsetting farm losses, 2014 income

For 2014 income, farm losses cannot be set against overall income when the taxpayer's net income from other sources exceeds €107,718 (article 156 of the French Tax Code). Mr Leroy is above this threshold.
"""},  # planted mistake: 107 718 € is the threshold for a later year; for 2014 income the text says 107 610 €
    {"title": "Letter on non-resident withholding tax", "client": "Ms Kowalski", "date": "2022-01-24", "kind": "letter",
     "text": """Salary paid to a non-resident, 2021

In 2021, the 20% withholding tax applies only to the part of the salary above €15,018 (article 182 A of the French Tax Code).
"""},
    {"title": "Note on corporate income tax", "client": "Delta Logistics", "date": "2021-05-17", "kind": "note",
     "text": """Corporate income tax rate, financial year 2021

For financial years opened in 2021, the standard rate of corporate income tax is 26.5% (article 219 of the French Tax Code). The participation exemption requires a holding of at least 5% of the share capital (article 219 of the French Tax Code).
"""},
    {"title": "Template: VAT engagement letter", "client": "(internal)", "date": "2026-10-05", "kind": "template",
     "text": """Engagement letter, VAT compliance

The standard rate of VAT is 20% (article 278 of the French Tax Code). We will prepare your returns on this basis.
"""},  # planted mistake: written after article 278 was repealed by the VAT recodification (2026-09-01)
    {"title": "Note on donations and the family quotient", "client": "Ms Petit", "date": "2025-03-05", "kind": "note",
     "text": """Your 2024 income

Donations made in 2024 to organisations helping people in hardship give a tax reduction of 75%, up to €1,000 (article 200 of the French Tax Code). This applies to your 2024 income.

For your 2024 income, the benefit of the family quotient is capped at €1,678 per half-share (article 197 of the French Tax Code).
"""},  # planted mistake: 1 678 € is the 2022-income cap; 2024 income is taxed with 1 791 €
    {"title": "Template: cap on local business tax", "client": "(internal)", "date": "2026-06-15", "kind": "template",
     "text": """Client note, cap on local business tax (CET)

Local business tax is capped at 1.531% of the added value of the business (article 1647 B sexies of the French Tax Code).
"""},  # correct today; the graph already holds the voted versions that lower it on 2028-01-01 and 2029-01-01
    {"title": "Template: tax credit for home help", "client": "(internal)", "date": "2025-11-03", "kind": "template",
     "text": """Client note, employing someone at home

Employing someone at home gives a tax credit of 50% of the amounts paid, up to €12,000, plus €1,500 per dependent child (article 199 sexdecies of the French Tax Code).
"""},
]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    from checker import Checker
    from graph_retriever import GraphRetriever
    from library import Library
    gr = GraphRetriever("cgi4")
    lib = Library(Checker("cgi4"), gr.g, gr._call)
    for d in DOCS:
        t = time.perf_counter()
        if args.dry_run:
            cites = gr._call(lib.analyse(d["text"], d["date"]))
        else:
            cites = gr._call(lib.add(d["title"], d["text"], d["date"], d["client"], d["kind"]))["citations"]
        print(f"{d['date']}  {d['title']}  ({time.perf_counter() - t:.1f}s)")
        for c in cites:
            figs = "; ".join(f"{x['quoted']}: {x['verdict']}" + (f" → {x['value_now']} since {x['changed_on']}"
                                                                    if x["verdict"] == "stale" else "") +
                             (f" (then {x['value_then']})" if x["verdict"] == "error_at_the_time" else "")
                             for x in c["figures"])
            print(f"   art. {c['article']:14s} as of {c['governing_date']}  {c['verdict']:18s} {figs}")


if __name__ == "__main__":
    main()

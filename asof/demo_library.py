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
    {"title": "Consultation — dons aux associations", "client": "M. et Mme Arnaud", "date": "2018-02-12",
     "kind": "consultation",
     "text": """Consultation — réduction d'impôt pour dons, revenus de 2017

Vous nous interrogez sur le traitement de vos dons au titre de l'année 2017. Les dons ouvrent droit à une réduction d'impôt sur le revenu égale à 66 % de leur montant, dans la limite de 20 % du revenu imposable (article 200 du CGI).

Pour les versements aux organismes d'aide aux personnes en difficulté, au titre de l'année 2017, le taux est porté à 75 % et ces versements sont retenus dans la limite de 531 € (article 200 du CGI).
"""},
    {"title": "Note — frais professionnels des salariés", "client": "M. Barreau", "date": "2018-03-20",
     "kind": "note",
     "text": """Note — déduction forfaitaire pour frais professionnels, revenus de 2017

Pour l'imposition des revenus de 2017, la déduction forfaitaire de 10 % pour frais professionnels est limitée à 12 183 € par salarié (article 83 du CGI).
"""},  # planted mistake: 12 183 € is the cap for 2016 income; 2017 income is taxed with 12 305 € (copied last year's figure)
    {"title": "Note — quotient familial et situation de famille", "client": "M. Durand", "date": "2015-03-02",
     "kind": "note",
     "text": """Note à l'attention de M. Durand — imposition des revenus de 2014

Pour l'imposition des revenus de 2014, l'avantage résultant du quotient familial est plafonné à 1 508 € par demi-part (article 197 du CGI).
"""},
    {"title": "Consultation — déficits agricoles", "client": "EARL des Tilleuls", "date": "2015-03-10",
     "kind": "consultation",
     "text": """Consultation — imputation des déficits agricoles, exercice 2014

Les déficits provenant d'exploitations agricoles ne sont pas imputables sur le revenu global lorsque le total des revenus nets d'autres sources excède 107 718 € (article 156 du CGI). Au titre de 2014, M. Leroy dépasse ce seuil.
"""},  # planted mistake: 107 718 € is the threshold for a later year; for 2014 the text said 107 075 €
    {"title": "Courrier — retenue à la source, non-résidents", "client": "Mme Kowalski", "date": "2022-01-24",
     "kind": "courrier",
     "text": """Courrier — salaires versés à une non-résidente, année 2021

Au titre de l'année 2021, la retenue à la source ne s'applique au taux de 20 % qu'à la fraction des sommes soumises à retenue qui excède 15 018 € (article 182 A du CGI).
"""},
    {"title": "Note — impôt sur les sociétés, exercice 2021", "client": "SAS Delta Logistique", "date": "2021-05-17",
     "kind": "note",
     "text": """Note — taux de l'impôt sur les sociétés, exercice 2021

Pour les exercices ouverts en 2021, le taux normal de l'impôt sur les sociétés est de 26,5 % (article 219 du CGI). Le régime des sociétés mères suppose de détenir au moins 5 % du capital (article 219 du CGI).
"""},
    {"title": "Modèle — lettre de mission TVA", "client": "(modèle interne)", "date": "2026-10-05",
     "kind": "modèle",
     "text": """Modèle de lettre de mission — obligations de TVA

Le taux normal de la taxe sur la valeur ajoutée est fixé à 20 % (article 278 du CGI). Nous établirons vos déclarations sur cette base.
"""},  # planted mistake: written after article 278 was repealed by the VAT recodification (2026-09-01)
    {"title": "Note — dons et quotient familial, revenus 2024", "client": "Mme Petit", "date": "2025-03-05",
     "kind": "note",
     "text": """Note — revenus de 2024

Au titre de l'année 2024, les versements aux organismes d'aide aux personnes en difficulté ouvrent droit à une réduction d'impôt de 75 %, retenus dans la limite de 1 000 € (article 200 du CGI).

Le plafond de l'avantage procuré par le quotient familial est de 1 678 € par demi-part au titre de 2024 (article 197 du CGI).
"""},  # planted mistake: 1 678 € is the 2022-income cap; 2024 income is taxed with 1 791 €
    {"title": "Modèle — plafonnement de la CET", "client": "(modèle interne)", "date": "2026-06-15",
     "kind": "modèle",
     "text": """Modèle de note client — plafonnement de la contribution économique territoriale

Le taux de plafonnement de la contribution économique territoriale est fixé à 1,531 % de la valeur ajoutée (article 1647 B sexies du CGI).
"""},  # correct today; the graph already holds the voted versions that lower it on 2028-01-01 and 2029-01-01
    {"title": "Modèle — crédit d'impôt emploi à domicile", "client": "(modèle interne)", "date": "2025-11-03",
     "kind": "modèle",
     "text": """Modèle de note client — emploi d'un salarié à domicile

Les sommes versées pour l'emploi d'un salarié à domicile ouvrent droit à un crédit d'impôt égal à 50 % de leur montant, retenues dans la limite de 12 000 €, majorée de 1 500 € par enfant à charge (article 199 sexdecies du CGI).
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

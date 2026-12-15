"""Load the CGI into HydraDB through SelfGraph in two phases.

facts: one insert.facts per article with its whole parameter history (params.article_param_facts) and the
       articles it cites (REFERS_TO, from the first version that cites them). Facts carry their own event_time,
       so supersede orders them by date in one write.
text:  every version as a source version of `cgi:<cid>`, oldest first, replace_source=True, event_time = start,
       no facts, so passages are searchable and citable as of any date. Lapses get a short tombstone version.

Usage: python load.py facts|text [--namespace cgi4] [--concurrency 4] [--only-gold]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time

from selfgraph.errors import TransientError

from common import WORK, load_corpus, load_questions
from graph import connect
from ingest import article_entity, iso, plan_article, resume_at
from params import SCHEMA, article_param_facts
from refs import RefFinder


async def retry(fn, label):
    for attempt in range(7):
        try:
            return await fn()
        except TransientError as exc:
            if attempt == 6:
                raise
            print(f"  retry {label} in {2 ** attempt}s: {str(exc)[:120]}", flush=True)
            await asyncio.sleep(2 ** attempt)


def article_facts(cid, rows, finder, num_to_cid) -> dict:
    num = rows.num.iloc[0]
    writes = plan_article(rows)
    versions = [{"text": w["text"], "start": w["event_time"], "end": w["meta"]["date_fin"],
                 "version_id": w["meta"]["version_id"], "etat": w["meta"]["etat"]} for w in writes]
    facts = article_param_facts(cid, num, versions)
    facts["entities"].insert(0, article_entity(cid, num))
    # the version chain: Article -IN_FORCE-> Version, one per version (or lapse), each from its start date;
    # IN_FORCE is capped at one per article, so supersede ends each version when the next one starts
    for v in versions:
        vid = v["version_id"] or f"lapse-{cid}-{v['start']}"
        ent = f"version:{vid.lower()}"
        facts["entities"].append({"type": "Version", "id": ent,
                                  "name": f"Article {num} CGI, version du {v['start']}" if v["version_id"]
                                  else f"Article {num} CGI : plus en vigueur depuis le {v['start']}",
                                  "properties": {"version_id": v["version_id"] or "", "from": v["start"],
                                                 "to": v["end"], "etat": v["etat"] if v["version_id"] else "ABROGE",
                                                 "num": num}})
        facts["relations"].append({"id": f"relation:inforce-{vid.lower()}", "from_entity": f"article:{cid.lower()}",
                                   "type": "IN_FORCE", "to_entity": ent, "event_time": v["start"],
                                   "properties": {"version_id": v["version_id"] or ""}})
    seen = set()
    for v in versions:
        if not v["version_id"]:
            continue
        for ref in finder.find(v["text"]):
            t = num_to_cid.get(ref.num)
            if t and t != cid and t not in seen:
                seen.add(t)
                facts["relations"].append({"from_entity": f"article:{cid.lower()}", "type": "REFERS_TO",
                                           "to_entity": f"article:{t.lower()}", "event_time": v["start"]})
    return facts


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["facts", "text"])
    ap.add_argument("--namespace", default="cgi4")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--only", default="", help="comma-separated article numbers")
    ap.add_argument("--only-gold", action="store_true")
    args = ap.parse_args()

    df = load_corpus()
    finder = RefFinder(set(df.num))
    latest = df.sort_values("date_debut").groupby("num").tail(1)
    num_to_cid = dict(zip(latest.num, latest.cid))
    gold = {q["gold"]["article_cid"] for q in load_questions()}
    groups = sorted(df.groupby("cid"), key=lambda kv: (kv[0] not in gold, kv[0]))
    if args.only:
        groups = [kv for kv in groups if kv[1].num.iloc[0] in set(args.only.split(","))]
    if args.only_gold:
        groups = [kv for kv in groups if kv[0] in gold]
    done_path = WORK / f"loaded_{args.namespace}_{args.phase}.txt"
    done = set(done_path.read_text().split()) if done_path.exists() else set()
    todo = [(cid, rows) for cid, rows in groups if cid not in done]
    print(f"{args.phase}: {len(todo)} articles to go ({len(done)} done)", flush=True)

    sem, t0, n = asyncio.Semaphore(args.concurrency), time.perf_counter(), 0
    async with connect(args.namespace, schema=SCHEMA, contradiction="supersede") as g:
        if args.phase == "facts":
            ents = [article_entity(cid, num) for num, cid in num_to_cid.items()]
            for i in range(0, len(ents), 500):
                await retry(lambda: g.insert.facts({"entities": ents[i:i + 500]}), "articles")

        async def one(cid, rows):
            nonlocal n
            async with sem:
                if args.phase == "facts":
                    facts = article_facts(cid, rows, finder, num_to_cid)
                    await retry(lambda: g.insert.facts(facts), cid)
                    k = len(facts["relations"])
                else:
                    writes = plan_article(rows)
                    skip = await resume_at(g, cid, writes)
                    for w in writes[skip:]:
                        await retry(lambda: g.insert.text(w["text"], source_id=f"cgi:{cid}", event_time=w["event_time"],
                                                          replace_source=True, metadata={**w["meta"], "cid": cid}), cid)
                    k = len(writes) - skip
                n += k
                with open(done_path, "a") as f:
                    f.write(cid + "\n")
                el = time.perf_counter() - t0
                print(f"  {cid} +{k}  total {n} in {el:.0f}s ({n / el:.2f}/s)", flush=True)
        await asyncio.gather(*(one(c, r) for c, r in todo))
    print(json.dumps({"phase": args.phase, "namespace": args.namespace, "items": n,
                      "seconds": round(time.perf_counter() - t0, 1)}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())

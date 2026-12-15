"""Load every version of every CGI article into HydraDB through SelfGraph.

Each article is one source (`cgi:<cid>`). Its versions are inserted oldest first with
`replace_source=True` and `event_time` = the version's start date, so SelfGraph keeps
the full version chain and `as_of` reads return the version in force on a date.
An article that stops being in force (abrogated, or a gap before its next version)
gets a short tombstone version at its end date, so it is not quoted after that.

No LLM: each version carries its facts explicitly (the Article entity), so ingest
is deterministic and free.

Usage: python ingest.py [--limit-articles N] [--namespace fiscalqa] [--concurrency 8]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time

import pandas as pd
from selfgraph import SelfGraph
from selfgraph import _ops
from selfgraph.errors import TransientError
from selfgraph._serde import L_SOURCE_VERSION
from selfgraph.ids import content_hash, normalize_source_text, source_version_id

from graph import connect

from common import WORK, load_corpus, load_questions
from params import SCHEMA, version_param_facts
from refs import RefFinder

END_OF_TIME = pd.Timestamp("2999-01-01")


def iso(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def plan_article(rows: pd.DataFrame) -> list[dict]:
    """The writes for one article: its versions in date order, plus tombstones where it lapses."""
    rows = rows.sort_values(["date_debut", "date_fin"])
    num = rows.num.iloc[0]
    writes = []
    recs = rows.to_dict("records")
    for i, v in enumerate(recs):
        writes.append({"text": v["texte_clean"], "event_time": iso(v["date_debut"]),
                       "meta": {"version_id": v["id"], "num": num, "etat": v["etat"],
                                "date_debut": iso(v["date_debut"]), "date_fin": iso(v["date_fin"])}})
        end = v["date_fin"]
        nxt = recs[i + 1]["date_debut"] if i + 1 < len(recs) else None
        lapses = pd.notna(end) and end < END_OF_TIME and (nxt is None or nxt > end)
        if lapses and (nxt is None or iso(nxt) != iso(end)):
            writes.append({"text": f"Article {num} du Code général des impôts : plus en vigueur depuis le {iso(end)}.",
                           "event_time": iso(end),
                           "meta": {"version_id": None, "num": num, "etat": "TOMBSTONE",
                                    "date_debut": iso(end), "date_fin": iso(nxt) if nxt is not None else "2999-01-01"}})
    return writes


def article_entity(cid: str, num: str) -> dict:
    return {"type": "Article", "name": f"Article {num} CGI", "id": f"article:{cid.lower()}",
            "properties": {"num": num, "cid": cid}}


def version_facts(cid: str, num: str, text: str, finder: RefFinder, num_to_cid: dict) -> dict:
    """The article itself, plus one REFERS_TO relation per other CGI article this version cites.
    A later version that stops citing an article retires that relation (replace_source).
    Cited articles are not repeated as entities: they are created once up front (ensure_articles), because
    each mention adds an evidence row to the cited article, and replace_source reads every evidence row of every
    entity a version mentions, so heavily cited articles made each insert slower until it timed out."""
    entities, relations, seen = [article_entity(cid, num)], [], set()
    for ref in finder.find(text):
        tcid = num_to_cid.get(ref.num)
        if not tcid or tcid == cid or tcid in seen:
            continue
        seen.add(tcid)
        relations.append({"from_entity": f"article:{cid.lower()}", "type": "REFERS_TO",
                          "to_entity": f"article:{tcid.lower()}"})
    p_ents, p_rels = version_param_facts(cid, num, text)
    return {"entities": entities + p_ents, "relations": relations + p_rels}


def version_ids(cid: str, writes: list[dict]) -> list[str]:
    sid = f"cgi:{cid}"
    return [source_version_id(sid, content_hash(normalize_source_text(w["text"]).encode("utf-8"))) for w in writes]


async def resume_at(g: SelfGraph, cid: str, writes: list[dict]) -> int:
    """How many of this article's writes are already in the graph (an earlier run stopped mid-article).
    The leading writes whose version nodes exist, provided the last of them is the source's current version."""
    store, ns = await g._reader(), g.namespace
    current = await _ops.current_versions(store, ns, f"cgi:{cid}")
    if not current:
        return 0
    ids, k = version_ids(cid, writes), 0
    while k < len(ids) and await store.get_node(ns, L_SOURCE_VERSION, ids[k]):
        k += 1
    while k and ids[k - 1] != current[-1]:
        k -= 1
    if not k:
        raise RuntimeError(f"cgi:{cid} holds versions this plan cannot place; reingest it in a fresh namespace")
    return k


async def ingest_article(g: SelfGraph, cid: str, writes: list[dict], finder: RefFinder, num_to_cid: dict) -> int:
    num = writes[0]["meta"]["num"]
    skip = await resume_at(g, cid, writes)
    if skip:
        print(f"  resuming {cid} at write {skip + 1}/{len(writes)}", flush=True)
    for w in writes[skip:]:
        facts = version_facts(cid, num, w["text"], finder, num_to_cid)
        for attempt in range(6):  # write contention and lease handovers are transient on HydraDB
            try:
                await g.insert.text(w["text"], source_id=f"cgi:{cid}", event_time=w["event_time"],
                                    replace_source=True, facts=facts, metadata={**w["meta"], "cid": cid})
                break
            except TransientError as exc:
                if attempt == 5:
                    raise
                print(f"  retry {cid} in {2 ** attempt}s: {exc}", flush=True)
                await asyncio.sleep(2 ** attempt)
    return len(writes) - skip


async def ensure_articles(g: SelfGraph, num_to_cid: dict) -> None:
    """Create every Article entity once, in large batches (a few seconds), before any version is inserted."""
    ents = [article_entity(cid, num) for num, cid in num_to_cid.items()]
    for i in range(0, len(ents), 500):
        await g.insert.facts({"entities": ents[i:i + 500]})
    print(f"{len(ents)} article entities in place", flush=True)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--namespace", default="cgi3")
    ap.add_argument("--limit-articles", type=int, default=0)
    ap.add_argument("--concurrency", type=int, default=8)
    args = ap.parse_args()

    df = load_corpus()
    finder = RefFinder(set(df.num))
    latest = df.sort_values("date_debut").groupby("num").tail(1)
    num_to_cid = dict(zip(latest.num, latest.cid))
    groups = list(df.groupby("cid"))
    # benchmark articles first, so evaluation can start before the whole code is in
    gold = {q["gold"]["article_cid"] for q in load_questions()}
    groups.sort(key=lambda kv: kv[0] not in gold)
    if args.limit_articles:
        groups = groups[: args.limit_articles]
    done_path = WORK / f"ingested_{args.namespace}.txt"
    done = set(done_path.read_text().split()) if done_path.exists() else set()
    todo = [(cid, plan_article(rows)) for cid, rows in groups if cid not in done]
    total = sum(len(w) for _, w in todo)
    print(f"{len(groups)} articles, {len(done)} already in, {len(todo)} to go ({total} writes)")

    # the schema caps HAS_VALUE at one per parameter; supersede retires a value when a later version states another
    g = connect(args.namespace, schema=SCHEMA, contradiction="supersede")
    sem = asyncio.Semaphore(args.concurrency)
    t0, n = time.perf_counter(), 0

    async with g:
        await ensure_articles(g, num_to_cid)

        async def one(cid, writes):
            nonlocal n
            async with sem:
                k = await ingest_article(g, cid, writes, finder, num_to_cid)
                n += k
                with open(done_path, "a") as f:
                    f.write(cid + "\n")
                if n and (n % 500 < len(writes)):
                    rate = n / (time.perf_counter() - t0)
                    print(f"  {n}/{total} writes, {rate:.1f}/s, eta {(total - n) / rate / 60:.0f} min", flush=True)
        await asyncio.gather(*(one(c, w) for c, w in todo))

    secs = time.perf_counter() - t0
    stats = {"namespace": args.namespace, "articles": len(groups), "writes": n, "seconds": round(secs, 1)}
    print(json.dumps(stats))
    json.dump(stats, open(WORK / f"ingest_{args.namespace}.json", "w"))


if __name__ == "__main__":
    asyncio.run(main())

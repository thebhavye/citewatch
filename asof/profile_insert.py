"""Count and time the Bolt queries behind one insert.text call (for OSS_NOTES)."""
import asyncio
import collections
import time

from selfgraph.stores import hydradb as h

from graph import connect

calls = collections.Counter()
secs = collections.Counter()
orig = h.HydraDBStore._exec


async def traced(self, query, params=None, *a, **k):
    t = time.perf_counter()
    try:
        return await orig(self, query, params, *a, **k)
    finally:
        key = " ".join(query.split())[:90]
        calls[key] += 1
        secs[key] += time.perf_counter() - t

h.HydraDBStore._exec = traced


async def main():
    import sys
    async with connect(sys.argv[1] if len(sys.argv) > 1 else "profile") as g:
        await g.insert.text("warm up", source_id="w", facts={"entities": [{"type": "Article", "name": "W"}]})
        calls.clear(); secs.clear()
        t = time.perf_counter()
        for i, d in enumerate(["2001-01-01", "2002-01-01", "2003-01-01"]):
            await g.insert.text(f"Le plafond est fixé à {1000 + i} €. " * 40, source_id="art-x", event_time=d,
                                replace_source=True, facts={"entities": [{"type": "Article", "name": "Article X"}]})
        total = time.perf_counter() - t
    print(f"3 inserts: {total:.2f}s, {sum(calls.values())} queries, {sum(secs.values()):.2f}s in queries")
    for k, n in sorted(calls.items(), key=lambda kv: -secs[kv[0]])[:15]:
        print(f"{n:4d} {secs[k]:6.2f}s  {k}")

asyncio.run(main())

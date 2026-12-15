"""Does each replace_source insert get slower as one source collects versions? (for OSS_NOTES)"""
import asyncio
import collections
import sys
import time

from selfgraph.stores import hydradb as h

from graph import connect

calls, secs = collections.Counter(), collections.Counter()
orig = h.HydraDBStore._exec


async def traced(self, query, params=None, *a, **k):
    t = time.perf_counter()
    try:
        return await orig(self, query, params, *a, **k)
    finally:
        key = " ".join(query.split())[:110]
        calls[key] += 1
        secs[key] += time.perf_counter() - t

h.HydraDBStore._exec = traced


async def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    ns = f"versions_{int(time.time())}"
    async with connect(ns) as g:
        await g.insert.text("warm", source_id="w")
        for i in range(n):
            calls.clear(); secs.clear()
            t = time.perf_counter()
            await g.insert.text(f"Le plafond est fixé à {1000 + i} euros. " * 30, source_id="art", event_time=f"{1950 + i}-01-01",
                                replace_source=True, facts={"entities": [{"type": "Article", "name": "Article X"}]})
            dt = time.perf_counter() - t
            if i in (0, 1, 9, 19, 39, 59, 79) or i == n - 1:
                rows = sum(calls.values())
                top = sorted(secs.items(), key=lambda kv: -kv[1])[:3]
                print(f"version {i + 1:3d}: {dt:5.2f}s, {rows} queries; slowest: " +
                      "; ".join(f"{calls[k]}x {v:.2f}s {k[:70]}" for k, v in top), flush=True)

asyncio.run(main())

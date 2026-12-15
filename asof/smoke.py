"""Smoke test: one source with three dated versions; search as_of must pick the right one."""
import asyncio

from selfgraph import KuzuStore, SelfGraph

VERSIONS = [
    ("1990-01-01", "Le plafond de déduction des déficits agricoles est fixé à 10 000 F."),
    ("2005-08-03", "Le plafond de déduction des déficits agricoles est fixé à 60 000 €."),
    ("2008-04-03", "Le plafond de déduction des déficits agricoles est fixé à 101 300 €."),
]


async def main() -> None:
    import os
    store = KuzuStore(":memory:") if os.environ.get("SMOKE_KUZU") else None  # None = local HydraDB node
    async with SelfGraph(store=store, extraction="regex") as g:
        print("store:", type(g.store).__name__ if hasattr(g, "store") else "?")
        for date, text in VERSIONS:
            facts = {"entities": [{"type": "Article", "name": "Article 156"}]}
            await g.insert.text(text, source_id="art-156", event_time=date, replace_source=True,
                                facts=facts, metadata={"version_id": f"v-{date}"})
        for when in ["1995-06-01", "2005-08-03", "2006-01-01", "2010-01-01", None]:
            res = await g.search("plafond déficits agricoles", kinds=["passage"], as_of=when, k=5)
            print(when, [(h.passage.source_version, h.passage.text[-12:]) for h in res.hits])


asyncio.run(main())

"""Read article 50-0's parameters at several dates from the graph (correctness check for the parameter model)."""
import asyncio
import sys

from graph import connect
from params import SCHEMA

NS = sys.argv[1] if len(sys.argv) > 1 else "p50"
ART = "article:legiarti000006302438"


async def main():
    async with connect(NS, schema=SCHEMA, contradiction="supersede") as g:
        for d in ["2005-06-01", "2009-06-01", "2012-06-01", "2015-06-01", "2021-06-01", None]:
            r = await g.neighbors(ART, depth=2, direction="out", as_of=d)
            names = {e.id: e.name for e in r.entities} if hasattr(r, "entities") else {}
            vals = sorted({f"{names.get(x.from_entity, x.from_entity)} -> {names.get(x.to_entity, x.to_entity)}"
                           for x in getattr(r, "relations", []) if x.type == "HAS_VALUE"})
            print(f"as_of {d}: {len(vals)} values")
            for v in vals[:4]:
                print("   ", v[:150])

asyncio.run(main())

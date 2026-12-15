"""Connection to the project's HydraDB node (docker-compose.yml) through SelfGraph."""
from __future__ import annotations

import os
import secrets
import socket
import time
from pathlib import Path

from selfgraph import HydraDBStore, SelfGraph

# HydraDB 0.5.0 answers `prop IN $list` from its index only for lists of up to 3 values; from 4 values on it scans
# every node of the label in the whole node (all namespaces): 0.1 s becomes ~11 s here, and replace_source times
# out at 30 s. Until that is fixed upstream, split such lookups into groups of 3 and merge, keeping the
# order, skip and limit semantics of match_nodes. (Reported to hydra-db/selfgraph.)
_IN_MAX = 3
_match_nodes = HydraDBStore.match_nodes


async def _match_nodes_split(self, ns, label, *, equals=None, any_of=None, order_by="id", skip=0, limit=1000,
                             id_gt=None):
    keys = [k for k, v in (any_of or {}).items() if k != "id" and len(v) > _IN_MAX]
    if len(keys) != 1 or len(any_of) != 1:
        return await _match_nodes(self, ns, label, equals=equals, any_of=any_of, order_by=order_by, skip=skip,
                                  limit=limit, id_gt=id_gt)
    key, values = keys[0], list(dict.fromkeys(any_of[keys[0]]))
    rows: dict[str, dict] = {}
    for i in range(0, len(values), _IN_MAX):
        part, page = {key: values[i:i + _IN_MAX]}, 0
        while True:
            got = await _match_nodes(self, ns, label, equals=equals, any_of=part, order_by=order_by,
                                     skip=page, limit=1000, id_gt=id_gt)
            for r in got:
                rows[r["id"]] = r
            if len(got) < 1000:
                break
            page += 1000
    field = "id" if order_by == "id" else order_by
    ordered = sorted(rows.values(), key=lambda r: (r.get(field) is None, r.get(field), r["id"]))
    return ordered[skip:skip + limit]

HydraDBStore.match_nodes = _match_nodes_split

# Every read without as_of (relations.list, entities.get, ...) first loads *every* scheduled version in the namespace
# (_ops.scheduled_versions via read_at), whatever the read asks for. The code has ~750 versions that take effect
# after today (laws already voted for 2027-2031), so each small list paid ~8 s. The schedule only changes when
# something is written, so keep it for a few minutes per namespace; writes through this process clear it.
# (hydra-db/selfgraph#1575; related to #1393.)
import selfgraph._ops as _ops  # noqa: E402

# The cached versions are complete histories, so which one is valid is still decided at each read's own time
# (version_as_of): a law taking effect while the app runs is picked up without a reload. Only a write that adds a
# scheduled fact changes the set, and the app writes none (documents are dated in the past). Concurrent first reads
# share one load instead of each scanning the schedule.
import asyncio  # noqa: E402

_SCHEDULE_TTL = 24 * 3600.0
_schedule_cache: dict[str, tuple[float, object]] = {}
_schedule_loading: dict[str, asyncio.Future] = {}
_scheduled_versions = _ops.scheduled_versions


async def _scheduled_versions_cached(runner, ns, at):
    hit = _schedule_cache.get(ns)
    if hit and time.monotonic() - hit[0] < _SCHEDULE_TTL:
        return hit[1]
    if ns in _schedule_loading:
        return await asyncio.shield(_schedule_loading[ns])
    fut = asyncio.get_running_loop().create_future()
    _schedule_loading[ns] = fut
    try:
        found = await _scheduled_versions(runner, ns, at)
        _schedule_cache[ns] = (time.monotonic(), found)
        fut.set_result(found)
        return found
    except BaseException as exc:
        fut.set_exception(exc)
        fut.exception()  # retrieved here, so a load nobody else awaited does not warn
        raise
    finally:
        _schedule_loading.pop(ns, None)


def clear_schedule_cache(ns: str | None = None) -> None:
    _schedule_cache.clear() if ns is None else _schedule_cache.pop(ns, None)

_ops.scheduled_versions = _scheduled_versions_cached


ROOT = Path(__file__).resolve().parent.parent
NODE_DIR = ROOT / ".hydradb"
PORT = int(os.environ.get("HYDRADB_PORT", "7687"))
NAMESPACE = os.environ.get("ASOF_NAMESPACE", "cgi")


def ensure_token() -> str:
    """Create the node's folders and auth token on first use; return the token."""
    for sub in ("store", "cache"):
        (NODE_DIR / sub).mkdir(parents=True, exist_ok=True)
    path = NODE_DIR / "auth-token"
    if not path.exists():
        path.write_text(secrets.token_hex(32) + "\n")
    return path.read_text().strip()


def wait_for_node(timeout: float = 120.0) -> None:
    """Block until the node answers a Bolt handshake."""
    hello = b"\x60\x60\xb0\x17" + b"\x00\x00\x04\x05" + b"\x00" * 12
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=1) as s:
                s.sendall(hello)
                if len(s.recv(4)) == 4:
                    return
        except OSError:
            pass
        time.sleep(1)
    raise SystemExit(f"HydraDB is not answering on 127.0.0.1:{PORT}; run `make up` first")


def connect(namespace: str = NAMESPACE, **options) -> SelfGraph:
    token = ensure_token()
    store = HydraDBStore(f"bolt://127.0.0.1:{PORT}", auth=("neo4j", token))
    return SelfGraph(store=store, namespace=namespace, **options)


if __name__ == "__main__":
    ensure_token()
    print("token ready in", NODE_DIR)

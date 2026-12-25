"""One Redis connection pool for the API's ordinary requests.

Every request used to build a client with its own pool, open a socket, run a
few commands and close it. ``request_redis`` hands out a client on a shared pool
instead. Closing that client gives its connection back and leaves the pool
alone, so callers keep their ``finally: await redis.aclose()``. The pool checks
a connection before handing it out and reconnects one Redis has closed.

Not used for the emergency stop, live approvals or the event WebSocket: those
keep a connection of their own.
"""

import asyncio
from weakref import WeakKeyDictionary

from redis.asyncio import ConnectionPool, Redis

# Per event loop, because a pooled connection belongs to the loop that opened it.
# The API has one loop; the test suite has one per test.
_pools: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, ConnectionPool]] = WeakKeyDictionary()


# For a worker's own long-lived client: notice a dead connection instead of waiting on it.
CONNECTION_CHECKS = {"socket_connect_timeout": 5, "socket_keepalive": True, "health_check_interval": 30}


def request_redis(url: object) -> Redis:
    """A client on the shared pool. Call it from inside the running event loop."""
    pools = _pools.setdefault(asyncio.get_running_loop(), {})
    key = str(url)
    if key not in pools:
        pools[key] = ConnectionPool.from_url(key, decode_responses=True)
    return Redis(connection_pool=pools[key])


async def close_request_redis() -> None:
    """Close this loop's pools, at shutdown."""
    for pool in _pools.pop(asyncio.get_running_loop(), {}).values():
        await pool.disconnect()

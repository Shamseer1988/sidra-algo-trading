"""Do the pages the AI cites exist?

A cited address is untrusted: the AI reads pages anyone can write. So only https
on the usual port is opened, only at public addresses, redirects are not
followed, and nothing but the status is read. TLS stays verified, so a name that
later resolves inside the network fails before a request is sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from collections.abc import Sequence
from urllib.parse import urlsplit

import httpx

MOST = 30
TIMEOUT = 5.0
OVERALL = 20.0

OK, MISSING, REFUSED, UNREACHABLE, NOT_CHECKED = "OK", "MISSING", "REFUSED", "UNREACHABLE", "NOT_CHECKED"


async def _public(host: str) -> bool:
    found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return bool(found) and all(ipaddress.ip_address(row[4][0]).is_global for row in found)


async def _one(client: httpx.AsyncClient, url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443) or parts.username:
            return NOT_CHECKED
        if not await _public(parts.hostname):
            return NOT_CHECKED
        async with client.stream("GET", url) as response:
            status = response.status_code
    except (httpx.HTTPError, OSError, ValueError, UnicodeError):
        return UNREACHABLE
    if status in (404, 410):
        return MISSING
    return OK if status < 400 else REFUSED  # many news sites turn away anything that is not a browser


async def check(urls: Sequence[str], transport: httpx.AsyncBaseTransport | None = None) -> dict[str, str]:
    """A state for every address. It never raises for what a page does."""
    wanted = list(dict.fromkeys(urls))
    found = dict.fromkeys(wanted, NOT_CHECKED)
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, transport=transport) as client:

        async def run(url: str) -> None:
            found[url] = await _one(client, url)

        with contextlib.suppress(TimeoutError):  # the ones not reached stay NOT_CHECKED
            await asyncio.wait_for(asyncio.gather(*(run(url) for url in wanted[:MOST])), OVERALL)
    return found

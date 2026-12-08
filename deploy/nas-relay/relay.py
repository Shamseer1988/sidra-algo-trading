#!/usr/bin/python3
"""SSH forced-command relay for the Z2 research VM (approved 28 Nov 2026).

The VM's relay key may only run this. It pipes stdin/stdout to one loopback
port on the NAS: 5433 (Postgres) or 6379 (Redis). Nothing else.
"""
import os
import socket
import sys
import threading

import subprocess

# The trading compose publishes no host ports for these, so the relay reaches
# the containers on their docker network, looking the address up each time
# (it changes when a container is recreated).
ALLOWED = {
    "5433": ("sidra-algo-trading-postgres-1", 5432),
    "6379": ("sidra-algo-trading-redis-1", 6379),
}

port = (os.environ.get("SSH_ORIGINAL_COMMAND") or "").strip()
if port not in ALLOWED:
    sys.stderr.write("refused\n")
    sys.exit(1)

container, target_port = ALLOWED[port]
address = subprocess.check_output(
    [
        "/usr/local/bin/docker",
        "inspect",
        "-f",
        '{{(index .NetworkSettings.Networks "sidra-algo-trading_internal").IPAddress}}',
        container,
    ],
    timeout=10,
).decode().strip()
sock = socket.create_connection((address, target_port), timeout=10)
sock.settimeout(None)
stdin = sys.stdin.buffer.raw if hasattr(sys.stdin.buffer, "raw") else sys.stdin.buffer
stdout_fd = sys.stdout.fileno()


def upstream() -> None:
    try:
        while True:
            data = os.read(0, 65536)
            if not data:
                break
            sock.sendall(data)
    except OSError:
        pass
    try:
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        pass


threading.Thread(target=upstream, daemon=True).start()
try:
    while True:
        data = sock.recv(65536)
        if not data:
            break
        view = memoryview(data)
        while view:
            n = os.write(stdout_fd, view)
            view = view[n:]
except OSError:
    pass
finally:
    sock.close()

# Redis

- `redis:7-alpine`, `--appendonly yes --maxmemory 384mb --maxmemory-policy noeviction`, `mem_limit 512m`.
- Volume `intraday-sentinel_redis_data` (AOF). Published only on NAS `127.0.0.1:6379`; VMs reach it via the relay.
- **No password** (`REDIS_URL=redis://redis:6379/0`). Protection is network-level: internal Docker
  network + loopback publish + forced-command SSH. Adding `requirepass` is a recommended hardening
  step (needs `REDIS_URL` updated on NAS and both VMs in one change).
- Contents are transient: scanner state, worker heartbeats (`verify-deployment.sh` reads VM worker
  snapshots from here), locks, caches. **Not backed up**; on loss, start an empty Redis and the
  workers re-populate it. Do this outside market hours: in-flight scanner state is lost.

Health: `/usr/local/bin/docker compose exec -T redis redis-cli ping` → `PONG`.
From a VM: `redis-cli -h 127.0.0.1 -p 6379 ping` (through the relay unit).

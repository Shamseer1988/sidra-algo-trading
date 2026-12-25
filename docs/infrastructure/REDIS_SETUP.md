# Redis

- `redis:7-alpine`, `--appendonly yes --maxmemory 384mb --maxmemory-policy noeviction`, `mem_limit 512m`.
- Volume `intraday-sentinel_redis_data` (AOF). Published only on NAS `127.0.0.1:6379`; VMs reach it via the relay.
- **Password:** optional, set by `REDIS_PASSWORD`. Without it, protection is network-level only:
  internal Docker network, loopback publish, forced-command SSH.
- Contents are transient: scanner state, worker heartbeats (`verify-deployment.sh` reads VM worker
  snapshots from here), locks, caches. **Not backed up**; on loss, start an empty Redis and the
  workers re-populate it. Do this outside market hours: in-flight scanner state is lost.

Health: `/usr/local/bin/docker compose exec -T redis redis-cli ping` → `PONG`.
From a VM: `redis-cli -h 127.0.0.1 -p 6379 ping` (with a password, set `REDISCLI_AUTH` first) (through the relay unit).

## Turning the password on

Outside market hours, preferably at a weekend. All hosts in one sitting: a host left with the old
`REDIS_URL` cannot connect. Make one password with `openssl rand -hex 24` (hex only, it goes into a URL).

1. VM 160 and VM 161: stop the workers (`docker compose stop`, in `/opt/sidra`, `/opt/sidra-manual-ai`
   and `/opt/sidra-compute`). Check `docker top` first: a running study is lost.
2. NAS `.env`: `REDIS_PASSWORD=<password>` and `REDIS_URL=redis://:<password>@redis:6379/0`.
3. VM 161: copy `deploy/compute-vm/compose.yml` to `/opt/sidra-compute` (compare first), and put
   `REDIS_PASSWORD=<password>` in its `.env` (mode 600).
4. VM 160: `REDIS_URL=redis://:<password>@127.0.0.1:6379/0` in `/opt/sidra/research.env` and in
   `/opt/sidra-manual-ai/manual-ai.env`.
5. NAS: `SIDRA_BUILD_COMMIT=$(git rev-parse HEAD) /usr/local/bin/docker compose up -d redis api web`.
6. VMs: `docker compose up -d` in the three folders, then `scripts/verify-deployment.sh` on the NAS.

To turn it off, empty `REDIS_PASSWORD`, restore the old `REDIS_URL` values and repeat steps 5 and 6.

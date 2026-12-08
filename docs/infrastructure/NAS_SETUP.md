# NAS setup (production control plane)

Target: Synology DSM 7.x, `/volume1/docker/sidra-algo-trading`, SSH user `Shamseer_Admin`,
address 192.168.150.50. Full step-by-step with screenshots-free instructions: HTML guide, chapter 4.

## Prerequisites
- DSM installed, a storage pool and `/volume1` created, static IP `192.168.150.50` (router reservation or DSM static) `[TO BE VERIFIED: gateway, DNS]`.
- Packages: **Container Manager** (provides Docker + `docker compose`), **Git Server** (provides `git`) or Entware git `[TO BE VERIFIED which one provides /usr/bin/git on the current NAS]`.
- Control Panel → Terminal & SNMP → Enable SSH. Control Panel → User → Advanced → Enable user home service.
- APC UPS on USB; Control Panel → Hardware & Power → UPS → enable, **Enable network UPS server**, permitted client 192.168.150.35 (Z2).

## Commands (run in: Synology SSH)
```sh
# 1. Checkout
sudo mkdir -p /volume1/docker && cd /volume1/docker
git clone https://github.com/Shamseer1988/sidra-algo-trading.git
cd sidra-algo-trading && git checkout main && git rev-parse HEAD

# 2. Environment (never commit; mode 600 -- Synology ACLs make new files 777)
cp .env.example .env && chmod 600 .env && vi .env
#   must include: COMPOSE_FILE=docker-compose.yml:docker-compose.lan-https.yml:docker-compose.nas-volumes.yml
#   LAN_HTTPS_HOST=192.168.150.50  LAN_HTTPS_PORT=8443  WEB_BIND_HOST=127.0.0.1  AUTO_CREATE_SCHEMA=false
#   DATABASE_URL user = POSTGRES_USER (today: intraday_sentinel, DB intraday_sentinel)

# 3. Volumes: on a NEW NAS create the externally-named volumes first (nas-volumes.yml expects them)
for v in postgres_data redis_data app_logs research_data caddy_lan_data caddy_lan_config; do
  /usr/local/bin/docker volume create intraday-sentinel_$v; done

# 4. Database first, then restore (DATABASE_SETUP.md), then migrations, then the app
/usr/local/bin/docker compose up -d postgres redis
/usr/local/bin/docker compose run --rm api alembic upgrade head
SIDRA_BUILD_COMMIT=$(git rev-parse HEAD) /usr/local/bin/docker compose up -d --build api web caddy
scripts/verify-deployment.sh
```

## Scheduled tasks (DSM Control Panel → Task Scheduler, user root)
| Task | Schedule | Command |
|---|---|---|
| Postgres dump | Daily 4:30 PM | `sh /volume1/docker/sidra-algo-trading/scripts/backup-postgres.sh` |
| Hyper Backup "HardDisk Bk" | `[TO BE VERIFIED]` | `/volume1/docker` → USB `usbshare1` (same NAS: not off-site) |

## Relay for the VMs (no published LAN ports)
```sh
mkdir -p ~/sidra-tunnel && cp deploy/nas-relay/relay.py deploy/nas-relay/backup-stream.sh ~/sidra-tunnel/
chmod 755 ~/sidra-tunnel/relay.py && chmod 700 ~/sidra-tunnel/backup-stream.sh
# add the three public keys as in deploy/nas-relay/authorized_keys.template
chmod 700 ~/.ssh && chmod 600 ~/.ssh/authorized_keys
```

## Verify
`https://192.168.150.50:8443` loads; `scripts/verify-deployment.sh` → `RESULT OK`;
`/usr/local/bin/docker compose ps` shows postgres/redis/api/web healthy, caddy up.

## Gotchas
- Always `ssh -T` and `/usr/local/bin/docker` from a non-interactive SSH.
- NAS `/tmp` is noexec; run scripts with `sh script`. No `pgrep`.
- Never run `pytest` here; only `scripts/run-tests.sh` (own `_test` database).
- Docker log driver is Synology `db` with no size cap `[TO BE VERIFIED rotation]`.

# API and web deployment (NAS)

- api: `infra/docker/api.Dockerfile` (python:3.12-slim, uvicorn :8000, user `sidra`), health `GET /api/v1/health/ready`.
  Other endpoints: `/api/v1/health`, `/api/v1/health/live`, `/api/v1/health/workers`.
- web: `infra/docker/web.Dockerfile` (Next.js :3000, `API_UPSTREAM=http://api:8000`), published `127.0.0.1:3001`.
- caddy: `caddy:2.10-alpine`, `infra/caddy/Caddyfile.lan`, `tls internal`, `https://192.168.150.50:8443`.
  Root CA in volume `intraday-sentinel_caddy_lan_data` (`/data/caddy/pki/authorities/local/root.crt`); every
  client device must trust it. Losing that volume = new CA = re-trust on every device.

## Deploy a commit (run in: Synology SSH)
Rules: never 8:15 AM–3:40 PM IST on a trading day; take `~/sidra-deploy/LOCK`; Shamseer's go.
```sh
cd /volume1/docker/sidra-algo-trading
git status --porcelain            # must be empty except known untracked files
git fetch origin && git checkout main && git pull --ff-only origin main
scripts/run-tests.sh              # read the result; stop on red
/usr/local/bin/docker compose run --rm api alembic upgrade head    # only if the commit adds a migration
SIDRA_BUILD_COMMIT=$(git rev-parse HEAD) /usr/local/bin/docker compose up -d --build --no-deps api web
scripts/verify-deployment.sh      # RESULT OK across all 5 services (VMs must be on the same commit)
```
The NAS compose no longer defines scanner/swing workers; never re-add them (double orders).

## Rollback
`git checkout <previous-sha>` then the same `up -d --build --no-deps api web`. If a migration ran,
downgrading needs `alembic downgrade <rev>` and is a separate, approved decision; prefer restoring the
pre-deploy dump only with Shamseer's approval.

# PostgreSQL setup and restore

- Image `postgres:16-alpine`, service `postgres`, volume `intraday-sentinel_postgres_data`,
  DB `intraday_sentinel`, owner role `intraday_sentinel` (= `POSTGRES_USER` in `.env`).
- Published only on NAS loopback `127.0.0.1:5433`. VMs reach it via the SSH relay.
- Extensions: only `plpgsql`. Roles on the cluster: `intraday_sentinel`, `sidra_research` (checked 9 Dec 2026).
- Migrations: Alembic, `apps/api/alembic/versions` (34 revisions, head `0034_portfolio_desk` on 9 Dec 2026).
- `AUTO_CREATE_SCHEMA` must be `false` in production (enforced in `app/core/config.py`).

## Roles
| Role | Used by | Rights |
|---|---|---|
| `intraday_sentinel` | NAS api; **also VM 161 today** | Owner of everything |
| `sidra_research` | VM 160 research-worker | `infra/sql/research_role.sql`: read market data/settings, write research + backtest tables, nothing live |
| `sidra_scanner` | — (recommended, not created) | Would need writes to order/session tables; design pending, see SECURITY_HARDENING.md S1 |

Roles are **not** in `pg_dump` output. On a fresh cluster create `sidra_research` before
restoring, or the 24 GRANT statements fail (seen in the 4 Dec 2026 restore test).

## Restore (run in: Synology SSH, project dir)
```sh
/usr/local/bin/docker compose up -d postgres
# 1. research role first (prompts nothing; choose the password outside chat)
/usr/local/bin/docker compose exec -T postgres psql -U intraday_sentinel -d intraday_sentinel \
  -v research_password="'<NEW_RESEARCH_PASSWORD>'" -f /dev/stdin < infra/sql/research_role.sql
#    (research_role.sql needs migration 0032's research schema; if it fails, run it again after step 2)
# 2. the dump (root-owned files: read them as root or through a container)
sudo sh -c 'gunzip -c backups/intraday-sentinel-YYYYMMDD-HHMMSS.sql.gz' | \
  /usr/local/bin/docker compose exec -T postgres psql -U intraday_sentinel -d intraday_sentinel -v ON_ERROR_STOP=0
# 3. confirm the head matches the code
/usr/local/bin/docker compose exec -T postgres psql -U intraday_sentinel -d intraday_sentinel -c "select * from alembic_version"
```
From the Z2 encrypted copy: `age -d -i /root/.config/sidra-backup-age.key FILE.sql.gz.age > FILE.sql.gz` (on Z2), then copy to the NAS.

## Restore test (do monthly; first done 4 Dec 2026, 22 min, 44/44 tables)
Restore into a throwaway container, never the live one:
```sh
/usr/local/bin/docker run -d --name pg-restore-test --network none -m 1g -e POSTGRES_PASSWORD=x postgres:16-alpine
sudo sh -c 'gunzip -c backups/<latest>.sql.gz' | /usr/local/bin/docker exec -i pg-restore-test psql -U postgres
/usr/local/bin/docker exec pg-restore-test psql -U postgres -c "select count(*) from information_schema.tables where table_schema='public'"
/usr/local/bin/docker rm -f pg-restore-test
```

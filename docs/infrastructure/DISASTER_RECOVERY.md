# Disaster recovery

First rule in every scenario: **live trading stays off** until the system is verified and Shamseer
switches it on. After any rebuild, run `check_settings.py` and confirm `live_trading` is OFF before
starting the scanner.

| # | Scenario | Lost | Needed | Order | Verify |
|---|---|---|---|---|---|
| A | NAS dead | DB, Redis, api/web/caddy, `.env`, dumps on the NAS | New Synology; newest Z2 `.age` dump + age key; `.env` copy (password manager) or re-issued secrets; GitHub | NAS_SETUP → volumes → postgres → research role → restore → `alembic upgrade head` → api/web/caddy → relay + authorized_keys → re-trust Caddy CA if lost → VMs reconnect by themselves | `verify-deployment.sh` OK; row counts vs dump; UI login; Upstox re-auth |
| B | Z2 dead | VMs 160/161, Z2 dump copies, age key (unless stored offline) | New host; GitHub; NAS `.env`; research_data copy if any | Proxmox → VM 161 first (scanner) → VM 160 → backup-sync cron with a NEW age key | `verify-deployment.sh`; `/health/workers` |
| C | Proxmox install lost, disks OK | Host config | `/etc/pve` copies | Reinstall PVE, re-add `local-lvm`/`hdd`, recreate VM configs pointing at existing disks (`qm rescan`) | VMs boot with same IPs |
| D | Research VM lost | research_data, studies | Its data copy (none today) | RESEARCH_VM_SETUP | isolation checks |
| E | Compute VM lost | nothing unique | NAS `.env` | COMPUTE_VM_SETUP, outside market hours | verify OK, no second scanner anywhere |
| F | Postgres corrupted | DB | Newest good dump | Stop api + VM workers → rename old volume (do not delete) → new volume → restore → migrations → start | row counts; `alembic_version` |
| G | Redis lost | transient state | — | `up -d redis`, restart workers after hours | `redis-cli ping`; heartbeats |
| H | Docker config broken | compose/images | GitHub + `.env` | `git status`/`git diff` to see local edits; `git checkout -- <file>`; rebuild | verify OK |
| I | GitHub unavailable | remote only | NAS checkout (full history), Windows clone, git bundle | Deploy from the NAS checkout; push to a new remote later | `git log` matches |
| J | Network down | VM↔NAS relay, broker | — | Relays reconnect (`Restart=always`); if the WAN IP changes, Upstox static-IP registration must be updated before live | `systemctl status nas-relay-*` |
| K | Power failure | — | UPS | NAS (NUT server) signals Z2 (`nut-client`) to shut down; on return Z2 starts VMs onboot (161 then 160); NAS containers `unless-stopped` | all healthy; no partial orders: reconcile in the UI |

## Commands for F (run in: Synology SSH; needs Shamseer's go; never during a session)
```sh
cd /volume1/docker/sidra-algo-trading
ssh sidra@192.168.150.61 "cd /opt/sidra-compute && docker compose stop"
ssh research "cd /opt/sidra && docker compose stop"
/usr/local/bin/docker compose stop api web
/usr/local/bin/docker compose rm -sf postgres
/usr/local/bin/docker volume create intraday-sentinel_postgres_data_new
# point nas-volumes.yml postgres_data.name at the _new volume (local edit), keep the old volume untouched
/usr/local/bin/docker compose up -d postgres
# then DATABASE_SETUP.md "Restore", then start api web, then the VM workers
```

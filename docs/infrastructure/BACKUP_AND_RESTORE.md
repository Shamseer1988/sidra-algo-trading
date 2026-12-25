# Backup matrix

Observed 9 Dec 2026. GitHub holds **code only** — no database, no `.env`, no datasets.

| What | Where it lives | Backup today | Frequency / retention | Off-site? | Gap / action |
|---|---|---|---|---|---|
| Postgres (all trading history, settings) | NAS volume `intraday-sentinel_postgres_data` | `scripts/backup-postgres.sh` (DSM Task Scheduler) → `backups/*.sql.gz`, 600 | Daily 4:30 PM, 30 days (33 files, 14 GB) | Copy on Z2 HDD (age-encrypted, daily 11:30 AM, 30 days) — same house | Add a true off-site copy (cloud/other location); monthly restore test |
| NAS `.env` (all secrets) | `/volume1/docker/sidra-algo-trading/.env` | Hyper Backup "HardDisk Bk" → USB on same NAS `[TO BE VERIFIED last run]` | `[TO BE VERIFIED]` | No | Keep an encrypted copy in a password manager |
| VM `compute.env`, `research.env` | VMs | None | — | — | Reproducible from NAS `.env` + templates in `deploy/` |
| Compose / relay / cron definitions | VMs, NAS home, Z2 | **Now in git: `deploy/`** | per commit | GitHub | Keep in step |
| Caddy root CA | volume `intraday-sentinel_caddy_lan_data` | None (named volumes are not selectable in Hyper Backup) | — | — | Export `root.crt` + `root.key` once to the password manager, or accept re-trusting devices |
| Redis | volume `intraday-sentinel_redis_data` | None | — | — | Transient by design |
| Research datasets | VM 160 `/opt/sidra/research_data` (4.6 GB), `/opt/sidra-lab/*_data` | None | — | — | Weekly rsync to the NAS share; or vzdump VM 160 |
| Parquet lake | VM 160 `/mnt/hdd-research/parquet` | None | — | — | Rebuildable; exclude |
| Proxmox VMs 160, 161 | `local-lvm` | **No vzdump job** | — | — | Schedule vzdump (PROXMOX_SETUP.md) |
| Proxmox host config | `/etc/pve` | None | — | — | Copy `/etc/pve/qemu-server/*.conf`, `/etc/network/interfaces`, `/etc/cron.d/sidra-backup-sync`, `/usr/local/sbin/sidra-backup-sync.sh` to the NAS |
| age key for Z2 copies | Z2 `/root/.config/sidra-backup-age.key` | None | — | — | **Store offline now**; without it the Z2 copies are unreadable |
| SSH keys | each machine | None | — | — | Regenerate on rebuild; `authorized_keys.template` lists who needs which |
| Upstox/Telegram/Firstock credentials | NAS `.env` + broker portals | Broker portals are the source | — | — | Re-issue from the portal on rebuild |
| GitHub repo | github.com | git bundle `D:\Dev Projetcs\Personal Projects\SIDRA-backups\` (9 Dec) | ad hoc | partial | Refresh the bundle on each release tag |
| DSM configuration | NAS | `[TO BE VERIFIED]` | — | — | Control Panel → Update & Restore → Configuration Backup → export `.dss` |

## Restoring

`scripts/restore-postgres.sh` on the NAS, as root (dumps made before 26 Dec 2026 are root-only),
after 3:40 PM or at a weekend. The database is about 14 GB, so allow that much free disk again.

- `--drill [dump]` loads a dump (the newest by default) into a throwaway container with no network,
  prints row counts and removes it. The live database is not touched.
- `--replace <dump>` loads the dump beside the live database and, only if the whole load succeeds,
  swaps the names. The old database is kept as `<name>_before_<time>`. It refuses while anything is
  connected, so stop `api` and the VM workers first.

## Restore testing
Monthly, first weekend: run `--drill`, and decrypt the newest Z2 `.age` file with
`age -d ... | gzip -t`. Check its date too: a missing recent file means the pull is failing. Record the
date and row counts in `~/sidra-deploy/log.txt`.

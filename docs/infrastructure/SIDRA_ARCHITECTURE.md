# SIDRA infrastructure architecture

Inventory taken read-only on **9 December 2026, 12:30–12:40 AM IST**. Values marked
`[TO BE VERIFIED]` were not observable from the machines and must be confirmed before a
rebuild. The full operational manual is
[`../SIDRA_COMPLETE_INFRASTRUCTURE_SETUP_AND_DISASTER_RECOVERY_GUIDE.html`](../SIDRA_COMPLETE_INFRASTRUCTURE_SETUP_AND_DISASTER_RECOVERY_GUIDE.html).

## Machines

| Machine | Address | OS / versions | Size | Role |
|---|---|---|---|---|
| Synology NAS `ShamseerNas` | 192.168.150.50 | DSM 7.4.1-90080, Docker 24.0.2, Compose v2.20.1, git 2.39.1 | 2 CPU, 5.8 GB RAM, 11 TB `/volume1` (26 % used) | Production control plane: Postgres, Redis, API, web, Caddy, backups, UPS master |
| HP Z2 Mini G4 `pve` | 192.168.150.35 | Proxmox VE 9.3.1, kernel 7.0.14-31-pve | i7-8700 (6C/12T), 32 GB, NVMe 500 GB (`local-lvm`), HDD 1 TB (`hdd`) | Hypervisor |
| VM 161 `sidra-compute` | 192.168.150.61 | Ubuntu 24.04.5, Docker 29.1.3, Compose 2.40.3 | 4 vCPU, 4 GB, 40 GB on `local-lvm`; onboot, start order 10 | scanner-worker, swing-worker |
| VM 160 `research` | 192.168.150.60 | Ubuntu 24.04.5, Docker 29.10.1, Compose 5.8.1 | 8 vCPU, 10 GB, 100 GB on `local-lvm` + 450 GB on `hdd` (`/mnt/hdd-research`); onboot, order 20 | research-worker, Uptime Kuma (:3001), Beszel (:8090) |
| VM 155 `win11` | 192.168.150.55 | Windows 11 | 8 GB | Not part of SIDRA (admin desktop) |
| LXC 120 jellyfin, 140 wireguard | — | — | — | Not part of SIDRA |
| Router / gateway | `[TO BE VERIFIED]` | — | — | Upstox static IP is tied to the WAN address |
| UPS | USB to NAS | APC Back-UPS RS 1000G-IN (NUT) | — | NAS is NUT server; Z2 runs `nut-client` |

## Services

```
                 LAN browsers ──https://192.168.150.50:8443──► Caddy (NAS)
                                                               │
             ┌──────────────── NAS  (docker compose project "sidra-algo-trading") ─────────────┐
             │  caddy ─► web:3000 (Next.js) ─► api:8000 (FastAPI + APScheduler)                 │
             │                                   │                                              │
             │                     postgres:5432 (16-alpine)   redis:6379 (7-alpine, AOF)       │
             │                     published 127.0.0.1:5433    published 127.0.0.1:6379         │
             │  ~/sidra-tunnel/relay.py  (SSH forced command, reaches the two containers)      │
             └───────────────▲─────────────────────────────▲────────────────────────────────────┘
                             │ ssh nas-relay 5433 / 6379    │ ssh nas-relay 5433 / 6379
               socat 127.0.0.1:5433/6379           socat 127.0.0.1:5433/6379
             ┌───────────────┴───────────┐       ┌────────┴──────────────────────────────┐
             │ VM 161 sidra-compute       │       │ VM 160 research                        │
             │ scanner-worker (app.worker)│       │ research-worker (app.research_worker)  │
             │ swing-worker               │       │ role sidra_research, no broker keys    │
             └────────────────────────────┘       └────────────────────────────────────────┘
             Z2 host cron 11:30 AM ── ssh (backup-stream.sh forced command) ──► NAS backups/
                 └─ age-encrypt ─► /mnt/pve/hdd/sidra-backups (30 days)
```

| Service | Host | Definition in repo | Runs as | DB role |
|---|---|---|---|---|
| postgres, redis, api, web, caddy | NAS | `docker-compose.yml` + `docker-compose.lan-https.yml` + `docker-compose.nas-volumes.yml` (via `COMPOSE_FILE` in `.env`) | git checkout of the deploy branch | `intraday_sentinel` (owner) |
| scanner-worker, swing-worker | VM 161 | `deploy/compute-vm/compose.yml` | `git archive <commit>` unpacked in `/opt/sidra-compute/src` | `intraday_sentinel` (owner) — see security finding S1 |
| research-worker | VM 160 | `deploy/research-vm/compose.yml` | `git archive <commit>` in `/opt/sidra/src` | `sidra_research` (least privilege, `infra/sql/research_role.sql`) |
| NAS relay | NAS | `deploy/nas-relay/relay.py`, `backup-stream.sh` | SSH forced commands | — |
| VM relays | VM 160, VM 161 | `deploy/nas-relay/nas-relay-*.service` | systemd + socat | — |
| Off-NAS backup copy | Z2 host | `deploy/proxmox/sidra-backup-sync.*` | root cron | — |

The NAS publishes no Postgres/Redis port to the LAN. Both are bound to the NAS loopback,
and the VMs reach them only through SSH keys whose `authorized_keys` entry can run nothing
but `relay.py` (`deploy/nas-relay/authorized_keys.template`).

## Why the VMs are not git checkouts

The VMs hold no GitHub credentials. They run an exact `git archive` of a commit taken from
the NAS checkout, stamped into the image with `SIDRA_BUILD_COMMIT`. `scripts/verify-deployment.sh`
on the NAS compares the commit and source fingerprint of all five services: api, web,
scanner, swing and research, the VM workers through their Redis heartbeats. "VM on main"
therefore means **the VM runs the commit that `main` points to**, proven by
`verify-deployment.sh`, not a `.git` directory on the VM.

## Security boundaries

1. Broker credentials (Upstox API key/secret, the token-encryption key) and the DB owner role
   belong on the NAS. **Today they are also on VM 161** (finding S1).
2. Research: own DB role, every broker/Telegram variable blanked in compose, read-only mounts
   for reference data.
3. Live trading is gated in the database (`check_settings.py` / health `live_trading`), not only
   by `.env`. The NAS `.env` has `APPLICATION_MODE=LIVE`, `LIVE_TRADING_ENABLED=true`; health
   reported `PAPER, live_trading=OFF` at the last deploy (log, 8 Dec 10:53 PM).

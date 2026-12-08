# Research VM (VM 160, 192.168.150.60)

Purpose: backtests, sweeps, walk-forward, dataset backfills, studies. Never places orders.

## Layout
| Path | What |
|---|---|
| `/opt/sidra/compose.yml` | `deploy/research-vm/compose.yml` (project `sidra-research`) |
| `/opt/sidra/research.env` (600) | `deploy/research-vm/research.env.example`; DB role `sidra_research` |
| `/opt/sidra/src` | `git archive` of the deployed commit; old ones kept as `src.bak-<ts>` |
| `/opt/sidra/research_data` (4.6 GB) | historical datasets (gzip CSV per instrument/month) — **persistent, back up** |
| `/mnt/hdd-research/parquet` (450 GB disk on Z2 HDD) | Parquet/DuckDB lake — rebuildable |
| `/opt/sidra-lab`, `/home/sidra/sidra-study` | ad-hoc study scripts and inputs mounted read-only (NSE cm/fo data) — back up `cm_data`, `fo_data` |
| `/opt/monitor` | Uptime Kuma :3001, Beszel :8090 (see MAINTENANCE.md) |
| cron (user) | `watch.sh` every 10 min → `/opt/sidra/watch.log` |

## Install (run in: Research VM SSH)
```sh
sudo apt update && sudo apt install -y git socat ca-certificates curl
curl -fsSL https://get.docker.com | sudo sh && sudo usermod -aG docker sidra   # re-login
sudo mkdir -p /opt/sidra && sudo chown sidra: /opt/sidra
# data disk
sudo mkfs.ext4 /dev/sdb   # NEW disk only -- destroys data
echo 'UUID=<uuid> /mnt/hdd-research ext4 defaults,nofail 0 2' | sudo tee -a /etc/fstab && sudo mount -a
# relay to the NAS
ssh-keygen -t ed25519 -f ~/.ssh/nas_relay -N '' -C Z2-research-relay   # add .pub to NAS (template)
cat deploy/nas-relay/ssh_config.vm >> ~/.ssh/config
sudo cp nas-relay-5433.service nas-relay-6379.service /etc/systemd/system/   # User=sidra
sudo systemctl enable --now nas-relay-5433 nas-relay-6379
```
Code (run in: Windows PowerShell or any admin shell with both SSH aliases):
```sh
SHA=$(ssh nas "cd /volume1/docker/sidra-algo-trading && git rev-parse main")
ssh nas "cd /volume1/docker/sidra-algo-trading && git archive $SHA" | ssh research "mkdir -p /opt/sidra/src.next && tar -x -C /opt/sidra/src.next"
ssh research "cd /opt/sidra && docker top sidra-research-research-worker-1"   # nothing long-running? (z2-rebuild rule)
ssh research "cd /opt/sidra && ts=\$(date +%Y%m%d-%H%M%S) && mv src src.bak-\$ts && mv src.next src && cp compose.yml compose.yml.bak-\$ts"
# set SIDRA_BUILD_COMMIT and image tag in compose.yml to $SHA, then:
ssh research "cd /opt/sidra && docker compose build && docker compose up -d"
```
Do not rebuild while a study runs inside the worker: it is killed (7 Dec 2026).

## Isolation checks
```sh
ssh research "docker exec sidra-research-research-worker-1 env | grep -E '^(UPSTOX|FIRSTOCK|TELEGRAM)_' | grep -v '=$' || echo no-broker-secrets"
ssh research "grep -c '^DATABASE_URL=postgresql+asyncpg://sidra_research:' /opt/sidra/research.env"   # 1
```
The role cannot write `live_*`, `paper_*`, `oms_*`, `order_intents`, `users`, `broker_credentials`
(`infra/sql/research_role.sql`). Results land in `backtest_*`/`research_*` tables, which the API reads.
Leftover: `research.env` still holds an old (pre-rotation, now invalid) `JWT_SECRET` and
`research.env.bak-20261129` holds old DB-owner credentials — remove both once approved.

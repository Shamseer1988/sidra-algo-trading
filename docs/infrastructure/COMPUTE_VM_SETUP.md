# SIDRA Compute VM (VM 161, 192.168.150.61)

Runs `scanner-worker` (`python -m app.worker`: market data WebSocket, scanning, **live order
submission when live trading is on**) and `swing-worker` (`app.swing_worker`, paper mode env).
Moved off the NAS on 7 Dec 2026; the NAS compose no longer defines them (a second scanner would
double every order).

Measured 9 Dec 2026 12:35 AM (idle market): 4 vCPU, 3.9 GB RAM with 1.3 GB used, disk 6.2 / 38 GB.
Limits in compose: scanner 1536 MB, swing 512 MB. Re-measure during a session before resizing.

## Layout
| Path | What |
|---|---|
| `/opt/sidra-compute/compose.yml` | `deploy/compute-vm/compose.yml` (project `sidra-compute`) |
| `/opt/sidra-compute/.env` | `SIDRA_BUILD_COMMIT`, `SIDRA_IMAGE_TAG` only |
| `/opt/sidra-compute/compute.env` (600) | `deploy/compute-vm/compute.env.example` — today a copy of the NAS `.env` |
| `/opt/sidra-compute/src` | `git archive` of the deployed commit; `src.bak-<ts>` older ones |
| `/opt/sidra-compute/logs` | worker logs |

## Install (run in: SIDRA Compute VM SSH)
Same as the research VM for Docker, socat and the relay (key comment `vm161-sidra-compute-relay`),
then:
```sh
sudo mkdir -p /opt/sidra-compute && sudo chown sidra: /opt/sidra-compute && cd /opt/sidra-compute
cp <repo>/deploy/compute-vm/compose.yml . && install -m 600 /dev/null compute.env   # fill from the NAS .env
printf 'SIDRA_BUILD_COMMIT=%s\nSIDRA_IMAGE_TAG=%s\n' <full-sha> <short-sha> > .env
```
Code: as for research (`git archive` from the NAS into `src.next`, swap, keep `src.bak-<ts>`), then
`docker compose build && docker compose up -d`. **Outside 8:15 AM–3:40 PM IST only** — restarting the
scanner during a session drops its WebSocket and any in-progress management.

## Health
```sh
ssh sidra@192.168.150.61 "docker ps --format '{{.Names}} {{.Status}} {{.Image}}'"
ssh nas "cd /volume1/docker/sidra-algo-trading && scripts/verify-deployment.sh"   # VM workers via Redis heartbeat
curl -sk https://192.168.150.50:8443/api/v1/health/workers
```
Recovery: `restart: unless-stopped` + relay units `Restart=always`. If the VM is lost, rebuild it
from this doc; nothing on it is unique except `compute.env` (recreate from the NAS `.env`).

## Open design issue (S1)
The header in the running compose says the VM is locked to paper with no live credentials. It is
not: see SECURITY_HARDENING.md S1. Any change is a live-order-path decision and needs Shamseer's go.

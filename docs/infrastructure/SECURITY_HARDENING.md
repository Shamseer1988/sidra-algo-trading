# Security findings and hardening (audit 9 Dec 2026)

Nothing below has been changed. Each item needs Shamseer's decision.

| ID | Severity | Finding | Recommendation |
|---|---|---|---|
| S1 | **High** | VM 161 `compute.env` is a full copy of the NAS secrets: DB owner `intraday_sentinel`, `JWT_SECRET`, `UPSTOX_API_KEY/SECRET`, `UPSTOX_TOKEN_ENCRYPTION_KEY`, `TELEGRAM_BOT_TOKEN` (hashes match the NAS). `scanner-worker` runs `APPLICATION_MODE=LIVE`, `LIVE_TRADING_ENABLED=true` -- set by Shamseer himself on 8/9 Dec for a live test (Gap-Up Fade, SHORT only, Telegram approval), so VM 161 *is* the live order host. The compose header still claims the opposite. | Decide the design: (a) accept that the scanner places orders from VM 161 and document it as the trust boundary (harden the VM, restrict its relay key, drop `JWT_SECRET`/Telegram if unused by the worker), or (b) move order submission back to the NAS (code change in the live order path). Either way, correct the header. |
| S2 | Medium | Compute relay key on the NAS has no `from=` restriction (research key has `from="192.168.150.60"`). | Prefix with `restrict,from="192.168.150.61"`. |
| S3 | Medium | No Proxmox VM backups; age key for off-NAS dumps exists only on Z2. | vzdump schedule; store the age key offline. |
| S4 | Medium | Only copy of dumps outside the NAS is on the Z2 HDD, which has 120 reallocated sectors; no off-premises copy. | Replace the HDD; add a cloud/off-site target. |
| S5 | Low | Redis has no password (network-isolated). | `requirepass` + update `REDIS_URL` everywhere in one change. |
| S6 | Low | VM 160 `research.env` holds a stale `JWT_SECRET`; `research.env.bak-20261129` holds pre-rotation DB-owner credentials (rotated 4 Dec, so invalid). | Delete both after approval. |
| S7 | Low | Repository is **public**; `main` has no branch protection. History scan: no `.env`, keys, dumps, or live passwords ever committed (only test/CI placeholders). | Consider making it private; enable GitHub secret scanning + push protection; protect `main` (PR required, no force push/deletion). |
| S8 | Info | NAS `.env` has `APPLICATION_MODE=LIVE`, `LIVE_TRADING_ENABLED=true`; live is off by the database control. | Keep using the DB control (`live-control.sh`, Shamseer only). |
| S9 | Info | Docker logs on the NAS use the Synology `db` driver without size limits. | Check DSM log retention `[TO BE VERIFIED]`. |

## Baseline (in place)
- SSH key-only on VMs (`sidra`, password auth off). NAS SSH user `Shamseer_Admin`.
- Postgres/Redis bound to NAS loopback; VM access only through forced-command keys.
- Containers: `no-new-privileges`, `cap_drop: ALL`, pids and memory limits.
- `.env` mode 600 (re-applied by `scripts/rotate-secrets.sh`; Synology ACLs make new files 777).
- Secrets rotated 4 Dec 2026 (`scripts/rotate-secrets.sh both`).
- Hook in `.claude/settings.json` blocks control scripts from automated sessions.
- Never `docker inspect` Cmd/Env, never print secrets; diagnostics say "configured: yes".

# Monitoring and maintenance

| Check | Tool / command | Frequency |
|---|---|---|
| Uptime, HTTP checks, Telegram alerts | Uptime Kuma `http://192.168.150.60:3001` | continuous |
| CPU/RAM/disk/temp of Z2, VMs, NAS | Beszel `http://192.168.150.60:8090` (+ beszel-agent on hosts) | continuous |
| Worker heartbeats | `GET /api/v1/health/workers` (Kuma monitor) | continuous |
| Deployment consistency | `ssh nas "cd /volume1/docker/sidra-algo-trading && scripts/verify-deployment.sh"` | after each deploy, weekly |
| DB dump ran | `ssh nas "tail -3 /volume1/docker/sidra-algo-trading/backups/backup.log"` | daily |
| Off-NAS copy ran | `ssh z2 "tail -2 /var/log/sidra-backup-sync.log"` | daily |
| UPS | `ssh nas "/usr/bin/upsc ups@localhost ups.status battery.charge"` → `OL`, 100 | weekly |
| Disk | `df -h` on NAS `/volume1`, VMs `/`, Z2 `pvesm status`; HDD SMART `smartctl -A /dev/sda` | weekly |
| Research worker | `/opt/sidra/watch.log` (cron 10 min) | as needed |
| Restore test | DATABASE_SETUP.md | monthly |
| OS updates | DSM (outside market hours), `apt upgrade` on VMs, Proxmox `apt dist-upgrade` | monthly, weekends |
| Old `src.bak-*` on VMs | keep the last 3 | monthly |
| Settings/trade review | read-only scripts listed in CLAUDE.md | daily after 3:30 PM |

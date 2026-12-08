# Host definitions outside the NAS compose

Read-only copies, taken on 9 Dec 2026, of everything that runs SIDRA outside
`docker-compose*.yml`, so a rebuild does not depend on files that existed only on a machine.
None of them contains a secret: env files are templates with key names only.

| Directory | Installed at | Doc |
|---|---|---|
| `compute-vm/` | VM 161 `/opt/sidra-compute/` | `docs/infrastructure/COMPUTE_VM_SETUP.md` |
| `research-vm/` | VM 160 `/opt/sidra/` | `docs/infrastructure/RESEARCH_VM_SETUP.md` |
| `nas-relay/` | NAS `~/sidra-tunnel/`, `~/.ssh/authorized_keys`; VM `/etc/systemd/system/`, `~/.ssh/config` | `docs/infrastructure/NAS_SETUP.md` |
| `proxmox/` | Z2 `/usr/local/sbin/`, `/etc/cron.d/` | `docs/infrastructure/PROXMOX_SETUP.md` |

When a host file changes, copy it here in the same PR. Deploying code to the VMs is
`git archive <sha>` from the NAS checkout; see the HTML guide, chapter 12.

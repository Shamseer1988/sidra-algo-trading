# Proxmox (HP Z2 Mini G4)

Observed: host `pve`, 192.168.150.35/24 on `vmbr0`, Proxmox VE 9.3.1, timezone Asia/Kolkata.
Storage: `local` (dir, 98 GB), `local-lvm` (lvmthin on the NVMe, 353 GB), `hdd` (dir on the 1 TB
Seagate ST1000LM035, **120 reallocated sectors**: replace it, keep nothing irreplaceable only there).

## Install (run in: Proxmox installer, then Proxmox Shell)
1. BIOS: enable VT-x/VT-d, power-on after AC loss = On.
2. Install Proxmox VE on the NVMe (ext4 + LVM-thin default). Hostname `pve`, IP 192.168.150.35/24,
   gateway `[TO BE VERIFIED]`, DNS `[TO BE VERIFIED]`.
3. Add the HDD as directory storage `hdd` (Datacenter → Storage → Add → Directory, mount `/mnt/pve/hdd`).
4. `apt install nut-client age` and point `/etc/nut/upsmon.conf` at the NAS UPS server
   (`MONITOR ups@192.168.150.50 1 <user> <password> slave`) `[TO BE VERIFIED: user/password from DSM UPS page]`.
5. SSH: put admin public keys in `/root/.ssh/authorized_keys`; `PasswordAuthentication no` once keys work.

## VMs (create from Ubuntu 24.04 cloud image or ISO, user `sidra`, key login only)
| VMID | Name | vCPU | RAM | Disks | IP | onboot / order |
|---|---|---|---|---|---|---|
| 161 | sidra-compute | 4 | 4096 MB (+2 GB swap in guest) | scsi0 40 GB local-lvm | 192.168.150.61 | 1 / 10 |
| 160 | research | 8 | 10240 MB | scsi0 100 GB local-lvm, scsi1 450 GB `hdd` → `/mnt/hdd-research` | 192.168.150.60 | 1 / 20 |

```sh
# example (run in: Proxmox Shell) -- adjust storage/image names
qm create 161 --name sidra-compute --cores 4 --memory 4096 --net0 virtio,bridge=vmbr0 \
  --scsihw virtio-scsi-single --scsi0 local-lvm:40,discard=on,iothread=1,ssd=1 --onboot 1 --startup order=10 --agent 1
```
Compute starts before research (order 10 vs 20): the scanner matters more.

## Backups of the VMs: MISSING today
There is no scheduled `vzdump` job (`/etc/pve/jobs.cfg` absent). Recommended (needs approval,
Datacenter → Backup → Add): VMs 160 and 161, daily 7:00 PM IST, mode snapshot, zstd, keep 7, to a
target that is **not** the Z2 HDD alone (NAS NFS/SMB share `[TO BE VERIFIED]`).
Exclude VM 160's 450 GB data disk (`backup=0` on scsi1); its Parquet lake is rebuildable from
`research_data` and the NAS candles.

## Off-NAS database copy (exists, since 7 Dec 2026)
`/etc/cron.d/sidra-backup-sync` → 11:30 AM daily, `/usr/local/sbin/sidra-backup-sync.sh`
(`deploy/proxmox/`): pulls the newest NAS dump over the `backup-stream.sh` key, encrypts with `age`
to `/mnt/pve/hdd/sidra-backups`, verifies decrypt + gzip, keeps 30 days.
**The age private key `/root/.config/sidra-backup-age.key` is the only way to read those files.
Keep an offline copy (password manager / printed) — if Z2 dies, the key dies with it.**

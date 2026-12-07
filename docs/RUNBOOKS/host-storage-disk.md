# Runbook: cold-storage disk at /srv/storage (D031)

<!-- sudoers: root-shell-runbook (one-time host setup, recovery and retirement of the disk; run from a root shell, not the narrowed operator allowlist) -->

A second internal disk holds large, rarely read data so the root disk stops filling. It is an old
laptop HDD (SMR, 5400 rpm): fine for sequential archives, wrong for databases or container layers.
Decision: D031 in `docs/ARGUS_V1_DECISIONS.md`. Tracking: [#483](https://github.com/pxm-0/argus/issues/483).

Real device IDs, UUIDs and serials stay on the server. Commands below use `<disk-id>` for the
`/dev/disk/by-id/` name of the whole disk.

## Layout

| Layer | Setting |
|---|---|
| Partition | one GPT partition, whole disk |
| Encryption | LUKS2, aes-xts. Slot 0: key file `/etc/cryptsetup-keys.d/storage.key` (root, 0400, directory 0700). Slot 1: operator passphrase, kept in the operator's password manager. |
| Unlock | `/etc/crypttab` entry `storage` with `luks,nofail,x-systemd.device-timeout=60s` |
| Filesystem | ext4, label `storage`, errors behaviour remount-ro (`tune2fs -e remount-ro`) |
| Mount | fstab `/dev/mapper/storage /srv/storage ext4 defaults,noatime,nofail,x-systemd.device-timeout=60s 0 2` |
| Mountpoint | the bare directory under the mount is `chattr +i`, so nothing lands on the root disk while the disk is absent |
| Header backup | `/root/storage-luks-header.img` (0400) and one copy off the host |

What the encryption protects: a disk that leaves the host (failure, disposal, theft). It does not
protect against root on the running host, which can read the key file.

Why the passphrase slot matters: the key file lives on the root disk. If the root disk dies, the
passphrase is the only way into the backups stored here.

## Boot behaviour

`nofail` on both the crypttab and fstab entries means a missing or dead disk never stops boot.
The cost is that it fails silently: services that write under `/srv/storage` (or a bind mount from it)
simply do not run, and a oneshot whose mount dependency fails ends *inactive*, not *failed*, so
`unit-failed` and the backup-staleness alerts do not fire. The `storage-mount:` alert exists for that.

Bind mounts from this disk must use `WantedBy=local-fs.target` or `nofail`, never `RequiredBy`;
otherwise a missing disk drops the host into emergency mode. Rehearse any new bind mount with the disk
absent on `oreochiserver-sim` (`docs/SERVER_SIM.md`) first.

## Install the guards (server, operator approval)

From `/srv/argus` after the PR is pulled:

```bash
sudo install -d -o root -g root -m 0755 /srv/argus/runtime/storage   # root-owned: only the root timer writes here
sudo install -m 0644 systemd/argus-storage-health.service systemd/argus-storage-health.timer /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/argus-storage-health.service
sudo systemctl daemon-reload
sudo systemctl enable --now argus-storage-health.timer
sudo systemctl start argus-storage-health.service
python3 -m json.tool runtime/storage/health.json     # counters only, no model or serial
sudo systemctl start argus-alert.service && argus alerts
```

`config/argus/host-storage.json` lists the mounts both `argus-alert` and `argus-storage-health`
check. Add each new bind target there in the same PR that creates it.

### Disk APM and SMART self-tests (host config, not in the repo)

The drive parks its heads aggressively; at install its load-cycle count was already high. Raise APM
and make it persist:

```bash
sudo hdparm -B 254 /dev/disk/by-id/<disk-id>
printf '/dev/disk/by-id/<disk-id> {\n    apm = 254\n}\n' | sudo tee -a /etc/hdparm.conf
```

Back up `/etc/smartd.conf`, then give this disk a short test daily and a long test weekly. smartd
ignores every line after `DEVICESCAN`, so put this line **above** Ubuntu's default `DEVICESCAN` line:

```text
/dev/disk/by-id/<disk-id> -a -o on -S on -n standby,q -s (S/../.././02|L/../../7/03) -m root -M exec /usr/share/smartmontools/smartd-runner
```

`sudo systemctl restart smartmontools`. `journalctl -u smartmontools -n 30` must show the disk with
its self-test schedule; after the first 02:00 run, `sudo smartctl -l selftest /dev/disk/by-id/<disk-id>`
lists a completed short test.

## Verify the alerts

Only while nothing depends on the disk (now), or in a maintenance window later:

```bash
sudo mount -o remount,ro /srv/storage
sudo systemctl start argus-alert.service && argus alerts    # storage-mount:/srv/storage, page, read-only
sudo mount -o remount,rw /srv/storage
sudo systemctl stop srv-storage.mount
sudo systemctl start argus-alert.service && argus alerts    # storage-mount:/srv/storage, page, not mounted
sudo systemctl start srv-storage.mount
sudo systemctl start argus-alert.service && argus alerts    # resolved
```

A missing or stale `runtime/storage/health.json` (timer never installed, or stopped for more than 26 h)
opens `smart-stale`; the last known per-disk SMART alerts stay open meanwhile.

## Unlock by hand

Key file (what boot does):

```bash
sudo systemctl start systemd-cryptsetup@storage.service srv-storage.mount
```

Passphrase only (root disk lost, disk moved to another machine):

```bash
sudo cryptsetup open /dev/disk/by-id/<disk-id>-part1 storage    # prompts for the passphrase
sudo mount /dev/mapper/storage /mnt
```

Damaged header: `sudo cryptsetup luksHeaderRestore /dev/disk/by-id/<disk-id>-part1 --header-backup-file <copy>`,
then open with the passphrase.

## Change keys

After any keyslot change, redo the header backup on the host and refresh the off-host copy:

```bash
sudo cryptsetup luksHeaderBackup /dev/disk/by-id/<disk-id>-part1 --header-backup-file /root/storage-luks-header.img.new
sudo mv /root/storage-luks-header.img.new /root/storage-luks-header.img && sudo chmod 0400 /root/storage-luks-header.img
```

The operator types any passphrase directly into `cryptsetup`; it is never passed on a command line,
in a file, or through an agent.

## Retire or replace the disk

1. Move data off and remove its bind mounts and `host-storage.json` entries (the alert then stops checking).
2. Comment out the crypttab and fstab entries, `daemon-reload`, unmount, `cryptsetup close storage`.
3. `sudo cryptsetup erase /dev/disk/by-id/<disk-id>-part1` destroys every keyslot; the data is then unreadable
   even with the passphrase. Delete the key file and both header backups.
4. A disk that no longer responds cannot be erased; the encryption is what protects it. Dispose of it as you would anyway.

## Rollback

- Guards: `sudo systemctl disable --now argus-storage-health.timer`, remove the two units, `daemon-reload`.
  Removing `/srv/storage` from `host-storage.json` stops the alert checks.
- Encryption (only while the disk holds nothing): restore the dated `/etc/fstab.bak-*` and
  `/etc/crypttab.bak-*` from before the change, unmount, `cryptsetup close storage`, `wipefs -a` the partition,
  and recreate plain ext4.

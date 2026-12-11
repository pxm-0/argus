# P5 Backup Retention

P5 adds retention pruning for approved backup artifacts. It does not enable
backups for additional workloads.

## Command

Preview:

```bash
scripts/argus-backup-prune
```

JSON preview:

```bash
scripts/argus-backup-prune --json
```

Apply:

```bash
scripts/argus-backup-prune --apply --confirm "prune argus backups"
```

## Rules

- Only workloads with `backup.backupAllowed=true` are considered.
- The destination must be under
  `/srv/argus/runtime/backups/<workload-id>`.
- `backup.retention.keepLast` decides how many newest run directories stay.
- Apply mode requires the exact confirmation phrase.
- Pruning writes an audit event.

## Current State

No active workload is backup-enabled. P4 stateful/admin workloads remain
backup-disabled until their restore gates are satisfied; the prior
`hello-nginx` source-only backup was retired with that workload. Live smoke
treats this as a passing no-op; it requires a valid latest artifact again as
soon as any active workload enables backup execution.

## Snapshot and dump retention (off-host backups)

These are separate from `argus-backup-prune` above and are enforced by the
scripts that create the archives:

- Server snapshots (`/var/backups/argus-snapshots`): newest 14 `*-nightly.tar.age`;
  reason-named snapshots 60 days or until pinned. See
  [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md).
- Kadath dumps in the pull dir: newest 14. Hastur: one encrypted copy of each
  part (`hastur-data`, `hastur-auth`), replaced by the daily run; the server keeps
  the newest 14 of each part in `/var/backups/argus-m5-workload-files/hastur`.
- `nodens` is static: it is covered by its image pin plus git, so it has no
  backup artifacts.
- `/var/backups/argus-m5-workload-staging`: each successful stage removes that
  workload's older backups, keeping the new one and any named in its
  `cutover.json` or `journal.json`, and failed stages with leftovers. A removed stage can no longer be undone with
  `argus-m5-workload-stage --rollback`.
- Metrics history (`runtime/metrics-history`): the collector compresses
  `metrics.jsonl` at 256 MB and keeps the newest 30 archives.

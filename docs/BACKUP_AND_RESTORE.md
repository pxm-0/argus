# Backup and Restore

P1 adds backup and restore planning without pretending every workload has a safe
automated backup.

## Commands

```bash
argus-backup-plan <workload-id>
argus-backup-run <workload-id> --confirm <workload-id>
argus-restore-plan <workload-id>
```

## Rules

- Backup plans come from `workloads/<id>/manifest.json`.
- `argus-backup-plan` is read-only.
- `argus-restore-plan` is read-only.
- `argus-backup-run` refuses unless `operations.backupAllowed=true`.
- `argus-backup-run` requires exact workload ID confirmation.
- Backup destinations must live under `/srv/argus/runtime/backups/`.
- Backup output is ignored by Git.
- Env files, secrets, database dumps, and named volumes require explicit future
  implementation before they can be backed up automatically.

## Current P1 Status

`hello-nginx` has a backup plan, but `backupAllowed=false`.

That is intentional for P1:

- the workload has no named volumes
- the workload has no database
- env backup is disabled
- source backup is disabled
- restore automation is not enabled

The current safe behavior is:

```text
argus-backup-plan hello-nginx    # prints plan
argus-backup-run hello-nginx     # blocked
argus-restore-plan hello-nginx   # prints manual restore notes
```

## Runtime Paths

Allowed backup destination pattern:

```text
/srv/argus/runtime/backups/<workload-id>/<timestamp>
```

`runtime/*` is ignored by `.gitignore`, so backup artifacts are not tracked.

## Restore

Restore remains manual in P1. Use `argus-restore-plan <workload-id>` to review:

- backup destination
- restore-tested status
- database restore command, if configured
- migration rollback notes

Do not restore over a running workload without first writing and reviewing a
rollback plan.

## Sandboxed database backups

Host-side `docker compose exec` cannot reach a sealed sandbox daemon, so any
pre-cutover database backup schedule stops working the moment a workload moves
(#266). Sandboxed databases are dumped through the domain's own rootless socket:

```bash
sudo ./scripts/argus-m5-workload-db-backup --workload kadath
```

The dump first resolves the `postgres` UID/GID from the exact immutable image
used by the workload, then verifies that every entry in the database volume is
owned by that mapped account. This matters because the retained images do not
share one account convention (Kadath uses `999:999`; Intake uses `70:70`). The
dump then runs inside the sandbox. Only the role and database name are selected
from the inspected container environment; the environment is never printed and
no credential is read from the repository. The artifact is verified with
`pg_restore --list` before it replaces the night's copy. A partial dump is
removed rather than kept. Artifacts land in
`/var/backups/argus-m5-workload-db/<workload>/`, root-owned `0600`, with the
newest 14 retained.

If the ownership preflight reports a mismatch, inspect it without changing the
workload:

```bash
sudo ./scripts/argus-m5-workload-db-backup \
  --workload kadath --action check-ownership
```

Repair is deliberately opt-in and workload-scoped. It snapshots the exact
PostgreSQL volume, stops only the selected database container when it is
running, applies the image-derived ownership repair, starts the container, and
requires both
`pg_isready` and a real `SELECT 1` query. It restores the snapshot if ownership
or PostgreSQL query readiness does not verify. A root-owned per-workload lock
prevents a scheduled dump and an ownership repair from overlapping:

```bash
sudo ./scripts/argus-m5-workload-db-backup \
  --workload kadath --action repair-ownership --confirm kadath
```

Run the normal backup service only after the repair command reports
`"verified": true`. Never use the repair action for an arbitrary container or
volume; the script refuses any volume that is not discovered from the selected
database service.

The timer is `Persistent=true`, so after a boot it can fire before the prod
cell's rootless daemon is up. The script then polls for up to 10 minutes for
the one database container, then waits for PostgreSQL readiness before the
dump; two matching containers fail at once. A failed run starts
`argus-alert-unit@` through the service's `OnFailure=`, so a miss alerts at
once instead of as `db-backup-stale` 26 h later.

Install the schedule per workload:

```bash
sudo install -m 0644 templates/systemd/argus-workload-db-backup@.service \
  templates/systemd/argus-workload-db-backup@.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now argus-workload-db-backup@kadath.timer
```

### Concordance editor

`concordance-editor` and `concordance-editor-staging` keep Postgres on a host
bind directory, so the ownership actions do not apply. Drafts, reviews and
accounts are in the database; build artifacts are reproducible and not dumped.

Restore drill into a scratch database, never over the live one (staging shown;
run the same against prod after its first dump):

```bash
sudo ./scripts/argus-m5-workload-db-backup --workload concordance-editor-staging
dump=$(sudo sh -c 'ls -t /var/backups/argus-m5-workload-db/concordance-editor-staging/*.dump | head -1')
d="sudo runuser -u argus-personal-sandbox -- docker --host unix:///var/lib/argus/personal-sandbox/docker.sock"
c=concordance-editor-staging-postgres-1
$d exec $c createdb -U archive restore_check
sudo cat "$dump" | $d exec -i $c pg_restore --exit-on-error --no-owner -U archive -d restore_check
$d exec $c psql -U archive -d restore_check -Atc "select count(*) from drafts"
$d exec $c dropdb -U archive restore_check
```

### Host-cluster databases (yog-sothoth)

yog-sothoth's three databases (`yogsoth_identity`, `yogsoth_project_a`,
`yogsoth_project_b`) live in the host's own PostgreSQL 18 cluster, not a sandbox
container, so its entry is in `HOST_POSTGRES_SPECS`. Each database is dumped by
`runuser -u postgres -- pg_dump -Fc`, verified with `pg_restore --list`, and only
then encrypted to the pull dir as `yog-sothoth-<part>-<stamp>.dump.age`, newest
14 per part on both sides. If any part fails to dump or verify, nothing from that
night is published. The ownership actions do not apply. The runtime itself stays
quarantined (#345); the backup only reads its data out
(pxm-0/yog-sothoth#58).

```bash
sudo systemctl enable --now argus-workload-db-backup@yog-sothoth.timer
sudo systemctl start argus-workload-db-backup@yog-sothoth.service   # first copy now
```

Restore drill into scratch databases, never over the live ones (repeat per part):

```bash
dump=$(sudo sh -c 'ls -1 /var/backups/argus-m5-workload-db/yog-sothoth/yog-sothoth-identity-*.dump | tail -1')
sudo -u postgres createdb restore_check_identity
sudo cat "$dump" | sudo -u postgres pg_restore --no-owner --no-acl -d restore_check_identity
# compare exact row counts per table against yogsoth_identity, then:
sudo -u postgres dropdb restore_check_identity
```

Retire any pre-cutover replacement, including user-level units, which do not
appear in a root `systemctl list-timers` sweep:

```bash
sudo -u oreo XDG_RUNTIME_DIR=/run/user/1000 systemctl --user disable --now kadath-backup.timer
```

After a workload migration, audit user crontabs, `/etc/cron.d`, system timers,
**and** every per-user `systemctl --user` timer for references to the old source
path or legacy container name. Two schedules were missed at M5 cutover because a
system-level sweep cannot see user-level units.

## Hastur file backup

Hastur runs in the prod cell (`personal-managed`, D030). Its data is the named
volume mounted at `/app/data`, and its login credentials are the sealed host
directory `/etc/argus/workload-credentials/hastur` that the container binds
read-only. `argus-m5-hastur-backup` streams `/app/data` out of the one running
`hastur` container with `tar` through the prod cell's own daemon (a hot copy),
and tars the credentials directory directly. Before D030 it archived the
legacy `/home/oreo/hastur` paths, which no longer receive writes:

```bash
sudo ./scripts/argus-m5-hastur-backup --workload hastur
```

Each archive is verified as listable before it replaces the night's copy; a
partial archive is removed rather than kept. Artifacts land in
`/var/backups/argus-m5-workload-files/hastur/`, root-owned `0700`, named
`<workload>-<part>-<stamp>.tar.gz`, with the newest 14 of each
(`hastur-data-*.tar.gz`, `hastur-auth-*.tar.gz`) retained. The auth tar still
unpacks to `auth/`. Archives made before #410 are named `data-*`/`auth-*`; they
count with the renamed part, so they age out within 14 days instead of piling up.

Freshness: `argus-alert` pages `file-backup-stale:hastur` when the last
successful `argus-hastur-backup.service` run finished more than 26 h ago (after
a reboot clears that finish time, it uses the timer's last trigger instead), and
a failed run pages at once through the unit's `OnFailure=`. On the Mac,
`argus-backup-pull` holds both hastur copies to the same staleness limit as the
kadath dumps (36 h): a late copy exits 3 with a notification.

Restore drill (2026-11-30, the 02:39 UTC run, made before the rename as
`data-20261130T023905Z.tar.gz` and `auth-20261130T023905Z.tar.gz`): each was
extracted into a root-only scratch directory under `/var/tmp`, then deleted.
The SQLite index passed `PRAGMA integrity_check` (7 tables, 8,719 rows). The
data archive held 56,153 files and 16,072 screenshots; every one of the 56,151
live files older than the archive stamp, including all 16,072 older
screenshots, was in it. The auth archive unpacked to `auth/` with the one
credential file byte-identical to the live one. The drill prints counts only,
never file names.

Rolling back to a release before #410 leaves the renamed `hastur-*` archives
outside the old prune, which only knows `data-*`/`auth-*`. After such a
rollback, delete the `hastur-data-*`/`hastur-auth-*` archives in the root dir
and the `hastur-*.tar.gz.age` copies in the pull dir by hand once a fresh
old-name copy exists.

The timer is `Persistent=true`, so after a boot it can fire before the prod
cell's rootless daemon has started the container. The script then polls for
up to 10 minutes for the one running `hastur` container before it fails; two
matching containers fail at once.

Install the schedule:

```bash
sudo install -m 0644 /opt/argus/current/templates/systemd/argus-hastur-backup.service \
  /opt/argus/current/templates/systemd/argus-hastur-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now argus-hastur-backup.timer
```

## Career-ops file backup

`career-ops-production`'s only state is its data directory
`/var/lib/argus/managed-data/career-ops-production` (CV, tracker, reports,
contacts), bound at `/data` and shared with the career-ops CLI run as `oreo`.
The hastur script backs it up too:

```bash
sudo ./scripts/argus-m5-hastur-backup --workload career-ops-production
```

It streams `/data` out of the one running `web` container with `tar`, as that
container's unprivileged `node` user. Root never walks the directory on the
host, so a symlink planted there by the container or the CLI cannot pull
other host files into the archive. A file missing the directory's ACLs is
unreadable to `node`, so tar fails and the run pages instead of skipping it;
re-run the runbook's `setfacl -R` line. The copy is hot: a CLI write during the
run may make tar exit non-zero, and the next night retries.

Artifacts land in `/var/backups/argus-m5-workload-files/career-ops-production/`
as `career-ops-production-data-<stamp>.tar.gz` (root `0700`, newest 14). One
age-encrypted copy goes to the pull directory, and `argus-backup-pull` on the
Mac keeps and verifies it like the hastur parts (36 h staleness limit).
`argus-alert` pages `file-backup-stale:career-ops-production` after 26 h, and a
failed run pages at once through `OnFailure=`.

Install the schedule only after the first production deploy, because the run
fails after 10 minutes when no `web` container is running:

```bash
sudo install -m 0644 /opt/argus/current/templates/systemd/argus-career-ops-backup.service \
  /opt/argus/current/templates/systemd/argus-career-ops-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now argus-career-ops-backup.timer
sudo systemctl start argus-career-ops-backup.service   # one run now, to prove it
```

Restore drill (required before the manifest status becomes `ok`): extract the
newest archive into a root-only scratch directory under `/var/tmp`, compare
file counts and the tracker file with the live directory, print counts only,
never file names or contents, then delete the scratch copy. Never restore over
the live directory while the workload runs.

## Nightly encrypted snapshots and the pull directory

`argus-backup-snapshot.timer` runs `scripts/argus-backup-snapshot --reason nightly`
at 02:10 UTC (`Persistent=true`, `RandomizedDelaySec=5m`), before the 02:35
workload dumps. Archives are age-encrypted to the public keys in
`/etc/argus/snapshot-recipients.txt` and stay in `/var/backups/argus-snapshots`
(root `0700`).

- Retention: only `*-nightly.tar.age` is pruned (newest 14). Reason-named
  snapshots (`pre-deploy` and similar) are kept 60 days, or until pinned with a
  `<archive>.pinned` file. `-unverified` archives are reason-named for
  retention (see "Unverified snapshots" below).
- After a successful run, encrypted archives are mirrored (never plaintext) to
  `/var/backups/argus-snapshots-pull` (`oreo:oreo 0750`, files `0640`) so the Mac
  can pull without root. Create it once:
  The script creates and chowns it itself; no manual step is needed.
- `/var/lib/argus/snapshot-last.json` (`{timestamp,size,m1Verified}`, `0644`) and
  `/var/lib/argus/backup-status.json` record freshness. The status file carries
  `staged_tar_verified` (the tar was verified before encryption) and
  `final_verified` (the final bytes were re-read; false for `.age`, because the
  identity is never on the server). A run that fails for any reason other than
  `argus-m1-verify` (age, disk, sqlite integrity and so on) triggers
  `argus-backup-snapshot-failure.service`, which writes `status: "failed"`. An
  `argus-m1-verify` failure does not: it writes `status: "unverified"` and exits 0.
- `--verify <file> [--identity <age identity>]` also compares against the previous
  snapshot in the same directory (`--previous FILE` to choose, `--no-compare` to
  skip) and fails if a `db/*` or `etc-argus/*` member disappeared or shrank by
  more than 50 percent. Run it from the Mac, which holds the identity.

### Unverified snapshots

A failing `argus-m1-verify` no longer aborts the run. The snapshot is still
written, encrypted, mirrored and recorded, but marked unverified:

- File name: `<stamp>-<reason>-unverified.tar.age` (reason cut to 29 characters
  so the label stays within 40), for example `...-nightly-unverified.tar.age`.
- The manifest gets `m1Verified: false` (`true` on success; `--verify` reads it,
  and archives written before this change read as `true`). The member
  `state/m1-verify.json` holds `{verified, exitCode, error}`, where `error` is the
  last stderr line of the verifier. It lives only in the encrypted archive.
- `snapshot-last.json` gains `m1Verified`. `backup-status.json` carries two
  fields: `status` is `"unverified"` (instead of `"ok"`) and `m1_verified` is
  `false` (`true` on a verified run).
- The run exits 0, so `argus-backup-snapshot-failure.service` does not fire.
  stderr gets `WARN argus-m1-verify failed; snapshot kept as unverified`, the
  text output line ends with ` m1Verified=false`, and `--json` carries
  `m1Verified`.
- **An unverified archive must be investigated, not restored blindly.**
  `--restore-plan` prints a warning for it.

Authoritative record: the manifest `m1Verified` and the member
`state/m1-verify.json`. The `-unverified` file name is only a hint, because an
operator `--reason` may itself end in `-unverified` on a verified snapshot.

Retention and diagnosis:

- `-unverified` archives are reason-named: kept 60 days (or until pinned with
  `<archive>.pinned`) and never counted among the newest 14 nightlies. While
  verification keeps failing no new `-nightly.tar.age` is written, so the newest
  14 verified nightlies are neither rotated out nor aged out (nightlies have no
  age limit) and stay the last known-good copies, while `-unverified` archives
  accumulate until the 60-day removal.
- `argus-m1-verify` inspects the live M1 state under the root at run time, not
  the copied members, so one unverified night can be transient (a write landing
  mid-run). Rerunning the unit can produce a verified `<stamp>-nightly.tar.age`.
- Run `scripts/argus-m1-verify` on the server, and read `state/m1-verify.json`
  (decrypt on the Mac) for `exitCode` and the stderr line.
- Find them with `scripts/argus-backup-snapshot --list` (names ending
  `-unverified.tar[.age]`) and check one with `--verify <file>`, which reports
  `m1Verified`. The next successful run overwrites `backup-status.json` back to
  `status: "ok"` / `m1_verified: true`, so the status file is not a history; the
  file names (kept 60 days on the server) record which nights were unverified.

Manual runs change too: `scripts/argus-backup-snapshot` with any `--reason` (the
bare command that `docs/RUNBOOKS/emergency-rollback.md` and
`docs/RUNBOOKS/sudo-narrowing.md` tell the operator to run before a rollback or
deploy) used to exit 1 and write nothing when `argus-m1-verify` failed. It now
exits 0 with a `<stamp>-<reason>-unverified` archive. Exit status is therefore no
longer proof of a good snapshot: look for the stderr `WARN argus-m1-verify failed;
snapshot kept as unverified`, the ` m1Verified=false` suffix on the text line, or
`m1Verified` in `--json` before relying on the snapshot for a rollback. The
runbooks are unchanged; this note is the only place that says so.

Monitoring blind spot (until the #409 alerting task lands): while verification
keeps failing, `snapshot-last.json` keeps getting a fresh timestamp, and on the
Mac `argus-backup-pull` still verifies the `-unverified.tar.age` with `--verify`
(exit 0), records it in `SHA256SUMS`, counts it as the newest verified archive
for its 36h staleness check and writes `.last-ok`. Neither freshness signal shows
a problem. Only `backup-status.json` (`status: "unverified"`, `m1_verified:
false`), the `-unverified` file name and the stderr WARN do. `argus-restore-drill`
may also pick an unverified archive as "newest".

Install:

```bash
sudo install -m 0644 systemd/argus-backup-snapshot.service \
  systemd/argus-backup-snapshot-failure.service systemd/argus-backup-snapshot.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now argus-backup-snapshot.timer
```

### Encrypted dumps

`argus-m5-workload-db-backup` and `argus-m5-hastur-backup` take
`--age-recipient-file FILE`. The dump or tar is verified in the root-only tree
first, encrypted in a root-only temp dir, then copied into the pull dir as a
fresh partial (`O_EXCL|O_NOFOLLOW`, so a symlink planted by oreo is never
followed) and published with `os.replace`. The snapshot mirror does the same. Kadath keeps the newest 14 copies there. Hastur keeps one
encrypted copy each of `hastur-data` and `hastur-auth`, which the Mac pulls
before the next daily run. The kadath
unit template passes the flag, but the installed kadath unit does not change
until you reinstall the template (below); without that step kadath stays
unencrypted. If the recipient file is ever malformed, the dump unit exits
nonzero after the verified dump is kept. Run hastur once by hand:

```bash
sudo ./scripts/argus-m5-hastur-backup --workload hastur --age-recipient-file /etc/argus/snapshot-recipients.txt
```

The age identity is held by the operator (password manager plus paper copy); it
is never stored on the server or in this repository.

### Root ExecStart from an oreo-owned tree

`argus-backup-snapshot.service`, `argus-backup-snapshot-failure.service` and the
kadath workload template run scripts from `/srv/argus` as root. That tree and
`scripts/argus-backup-snapshot` are owned by oreo today, so anything that can
write as oreo can get code run as root nightly. These three units are on the
sudo-narrowing repoint list: when releases move to root-owned `/opt/argus/current`,
change their `ExecStart` and `WorkingDirectory` paths with the other `argus-*`
units. No ownership precheck is added meanwhile; it would fail the unit on the
current server and stop backups.

### Rollback

Archives are never touched by a rollback. To undo the whole PR on the server:

```bash
sudo systemctl disable --now argus-backup-snapshot.timer
sudo rm /etc/systemd/system/argus-backup-snapshot.{service,timer} /etc/systemd/system/argus-backup-snapshot-failure.service
# reinstall the previous kadath unit template (without the age recipient flag) from the prior release
sudo systemctl daemon-reload
```

Reverting the docs-only commit f3d4214 does not roll anything back. Delete
the pull-dir copies by hand if wanted.

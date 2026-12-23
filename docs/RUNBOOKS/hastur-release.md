# Release a new Hastur version

Hastur is an accepted M5 cutover workload in `personal-managed`, not a
typed-deploy one. A release replaces its image through
`argus-m5-workload-cutover --refresh` (see
[Refreshing an accepted target](../ARGUS_M5_WORKLOAD_CUTOVER.md#refreshing-an-accepted-target)).
The named data volume, the sealed credentials, the egress policy, the ingress
socket and the tailnet route on `:8445` all stay as they are.

Steps 1, 3 and 4 run in a root shell on `oreochiserver`, each with the
operator's approval. Never print the runtime Compose: it holds captured
environment values.

```bash
SCRIPTS=/opt/argus/current/scripts
DOCKER="runuser -u argus-personal-managed -- docker --host unix:///var/lib/argus/personal-managed/docker.sock"
hastur() { $DOCKER ps -q --filter label=com.docker.compose.project=hastur --filter label=com.docker.compose.service=hastur; }
```

## 1. Import the image

Hastur's `Publish image` workflow publishes every green `main` commit as a
single-layer image and prints `ghcr.io/pxm-0/hastur@sha256:<digest>` with its
commit in the run summary.

```bash
$SCRIPTS/argus-image-import --domain personal-managed --image ghcr.io/pxm-0/hastur@sha256:<digest>
$DOCKER create --name argus-import-probe --network none <imageId> true && $DOCKER rm argus-import-probe
```

The import changes nothing that runs. Keep the printed `imageId`. If the probe
fails with `EOVERFLOW`, stop: the image cannot run in this cell.

## 2. Pin it in a PR

In `SPECS["hastur"]["image_refresh"]` of `scripts/argus-m5-workload-cutover`,
set `image` to the `imageId`, `revision` to the commit, and each `checks`
entry to that file's SHA-256 at the commit:

```bash
git -C <hastur checkout> show <commit>:src/server.mjs | shasum -a 256
```

Update the same values in `tests/test_argus_m5_workload_cutover.py`. Merge
after CI is green.

## 3. Deploy

1. Install the merged release. In an `oreo` shell, never as root:
   `git -C /srv/argus pull --ff-only`. Then, in the root shell, with the merge
   commit copied from the PR page on GitHub:
   `$SCRIPTS/argus-release-install --sha <merged sha>`.
2. Note the running image and the row counts:

   ```bash
   $DOCKER inspect --format '{{.Image}}' "$(hastur)"
   curl -fsS https://<tailnet name>:8445/api/stats
   ```

3. Back up. The result must be `success`, with a new `hastur-data` and a new
   `hastur-auth` archive:

   ```bash
   systemctl start argus-hastur-backup.service
   systemctl show argus-hastur-backup.service -p Result
   ls -lt /var/backups/argus-m5-workload-files/hastur | head -5
   ```

4. Stop every workload's reconcile timer. They share one lock with the refresh,
   which does not wait for it. The second command must list nothing before you
   go on:

   ```bash
   TIMERS=$(systemctl list-units --plain --no-legend --state=active 'argus-m5-workload-*.timer' | awk '{print $1}')
   systemctl stop $TIMERS
   systemctl list-units --plain --no-legend --state=activating,active 'argus-m5-workload-*.service'
   ```

5. Right before the refresh, check that no crawl or sorting job holds Hastur's
   job lock. The refresh would kill it. If this fails, wait and repeat it:

   ```bash
   $DOCKER exec "$(hastur)" test ! -e /app/data/hastur.lock && echo idle
   ```

6. Refresh:

   ```bash
   $SCRIPTS/argus-m5-workload-cutover --workload hastur --refresh --acknowledge-m5-workload-refresh
   ```

   It checks the image ID, labels, file digests and syntax before it stops
   anything. If the new version does not become healthy within five minutes, it
   puts the previous Compose back and starts the previous image, but does not
   check that this worked.
7. Always, also after a failed refresh, run one reconcile, which checks health
   and the route, and start the timers again. If the reconcile fails, Hastur is
   down: go to the rollback.

   ```bash
   systemctl start argus-m5-workload-hastur.service; systemctl show argus-m5-workload-hastur.service -p Result
   systemctl start $TIMERS
   ```

## 4. Verify

- The refresh printed `"refreshed": true`, `"targetHealthy": true` and
  `"egressPolicyDrift": false`.
- `https://<tailnet name>:8445/api/health` answers 200. `degraded` is a
  warning to read, not a failed release; only `fail` answers 503.
- `posts` in `/api/stats` is not lower than in step 3.2. The dashboard can show
  fewer, because it counts a post stored twice once.
- The next scheduled crawl finishes.
- First release with the media gallery only: sort the existing media once. It
  holds the job lock, so run it between crawls; if it is interrupted, run it
  again and it continues.

  ```bash
  $DOCKER exec "$(hastur)" node src/archive/classify-media.mjs
  ```

## Rollback

Revert the pin PR, merge it, and repeat step 3 with the previous image, which
is still loaded in the cell. Do not prune images there while they are rollback
targets. If Hastur is down, skip 3.2, 3.3 and 3.5: the refresh does not need a
running container, and the volume stays.

A version older than Hastur PR 6 skips every crawl while a lock file from a
killed job exists, and still reports healthy. After rolling back to one, and
only while `currentJob` in `/api/jobs/current` is `null`, remove a leftover lock:

```bash
$DOCKER exec "$(hastur)" rm -f /app/data/hastur.lock
```

The database is not rolled back. Hastur's schema changes up to the media
gallery only add a table and a nullable column, so the older version reads and
writes the newer database. Restore the backup from step 3 only if data is
damaged, into an isolated path first
([stateful restore gates](stateful-restore-gates.md)).

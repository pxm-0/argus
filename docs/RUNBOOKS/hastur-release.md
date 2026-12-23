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

1. Install the merged release:
   `git -C /srv/argus pull --ff-only`, then
   `$SCRIPTS/argus-release-install --sha <merged sha>`.
2. Check that no crawl is running. The refresh stops the container, which
   would interrupt it. `currentJob` must be `null`:

   ```bash
   curl -fsS https://<tailnet name>:8445/api/jobs/current
   ```

3. Back up, and require both parts to be new and the unit to succeed:

   ```bash
   systemctl start argus-hastur-backup.service
   systemctl show argus-hastur-backup.service -p Result
   ls -l /var/backups/argus-m5-workload-files/hastur | tail -4
   ```

4. Note the running image for the rollback:
   `$DOCKER inspect --format '{{.Image}}' "$(hastur)"`.
5. Refresh with the reconcile timer stopped, so the two cannot meet:

   ```bash
   systemctl stop argus-m5-workload-hastur.timer
   $SCRIPTS/argus-m5-workload-cutover --workload hastur --refresh --acknowledge-m5-workload-refresh
   systemctl start argus-m5-workload-hastur.timer
   ```

   It checks the image ID, labels, file digests and syntax before it stops
   anything. If the new version does not become healthy within five minutes, it
   restores the previous Compose and starts the previous image. Start the timer
   again in that case too.

## 4. Verify

- The refresh printed `"refreshed": true`, `"targetHealthy": true` and
  `"egressPolicyDrift": false`.
- `https://<tailnet name>:8445/api/health` answers 200. `degraded` is a
  warning to read, not a failed release; only `fail` answers 503.
- The dashboard's post count is not lower than before.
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
targets.

The database is not rolled back. Hastur's schema changes only add tables and
nullable columns, so an older version reads the newer database. Restore the
backup from step 3 only if data is damaged, into an isolated path first
([stateful restore gates](stateful-restore-gates.md)).

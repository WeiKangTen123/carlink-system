# Carlink PC copy (the second copy of production's backup)

Production's nightly backup (`infra/backup.sh`) stays on the server, and the
case photos and PDFs exist only in the live data volume. If that disk or VM
is lost, both go together. The owner chose (26 Dec 2026) a copy on their own
PC instead of a paid cloud bucket. This folder does that, once a day:

```
server (read only)                          owner's PC (~/carlink-backups/prod/)
/root/.carlink-backup/.../nightly/  --1-->  db/        newest 30 copies, each checked
data volume, incidents/             --2-->  files/     only new or changed files
                                            removed/   files the server no longer has, and older
                                                       versions of changed files: 30 days
```

- `pull_backup.sh` (runs on the PC, in Git Bash): one run.
  1. It asks the server for its newest nightly copy (at least 10 minutes old, so not one still being written) and a list of `incidents/`: the filed cases' photos and PDFs, the same files `backup.sh`'s offsite mirror would hold.
  2. It downloads the database copy if this PC doesn't have it yet. Each copy is checked: the same checksum as on the server, SQLite's `integrity_check`, its case count. The list is checksummed too.
  3. It downloads the files that are new, or whose size or time changed. They come in checksummed batches of about 200 MB; `--max-mb N` caps one run, and the rest comes next run. Before a changed file is overwritten, the PC's older version moves to `removed/<day>/`, so a file damaged on the server can't wipe out the good one at once.
  4. Unless there was a safety stop (below): the oldest database copies beyond 30 are deleted, files the server deleted (by a user or by the retention rule) move to `removed/<day>/`, and `removed/` days older than 30 days are deleted.
- `server_part.sh`: the server's half. It is sent over ssh each run (line endings stripped) and deleted afterwards; it is never installed on the server.
  - It only reads production: it uses `sudo -n` to read, at low CPU and disk priority.
  - It refuses a volume whose compose project isn't Carlink's: `infra`, or `carlink-staging` for `--env staging`.
  - It opens each file without following links.
  - It writes only its own work folder under `~/.carlink-pc-work/`, and refuses to write if that would leave less than 6 GB free on the server's disk (the apps refuse uploads below 3-5 GB).
  - It removes the folder at the end, also after a failure. What a cut-off run leaves goes after a day.
- `install_task.ps1`: the daily Windows task.

Left out of the copy:
- the app's own state and temp files (names starting with `.`, `*.tmp`, `*.part`, `*.part.pdf`);
- links;
- names a PC can't hold. Only letters, digits, space and `_ . @ + = , ( ) -` are kept, and of two paths that differ only in case, one is kept. The rest are counted as "skipped" in the status. (Folders that differ only in case are one folder on a PC; the PC compares paths without case.)

Exit 0 means the copy was made and checked. Exit 1 means it failed, and `status/last-failed.txt` says why. The one exception is "another copy is running". Logs are in `logs/`.

- **Safety stop:** the run exits 1 and says why in `last-failed.txt` when:
  - the server suddenly lists far fewer files than the PC has (more than 20, and more than a tenth);
  - a database copy has fewer than half the cases of the last one;
  - more than 5 files, and more than a tenth of the files fetched, still don't match the server's list.

  The new database copy and new or changed files are still saved (a changed file's older version is kept in `removed/`). But no database copy is deleted, nothing moves to `removed/`, and no `removed/` day is deleted.

  The first two are **put on hold** (`status/hold.txt`; `--status` shows it) the moment they are found, so a run that then fails or is cut off still leaves the hold. Every run stops the same way, also on the same or the next small copy, until a run with `--allow-shrink`. Run that once only if the server really lost them on purpose. For 30 days after it clears a hold, no database copy and no `removed/` day is deleted (`status/hold-cleared.txt`), so a mistaken `--allow-shrink` can't at once delete the copies the hold kept.

  The third clears itself: the next run fetches the files again.
- **Files left to fetch:** a file that changed on the server while it was being copied is fetched next run. The status says how many.

## Set up (once, on the owner's PC)

1. Make the folder **outside OneDrive**. The script refuses a path with "OneDrive" in it: Desktop, Documents and Pictures sync to Microsoft's cloud, and these copies hold customers' personal data. Then copy the scripts from `master`. Run this inside the repo's folder. `git show` writes the files as git stores them, so the `.sh` files keep LF line ends:
   ```bash
   git fetch origin
   mkdir -p ~/carlink-backups/bin
   for f in pull_backup.sh server_part.sh install_task.ps1; do
       git show origin/master:infra/pc-backup/$f > ~/carlink-backups/bin/$f
   done
   ```
2. Name the gcloud account the PC is signed in with. Only this file holds it; it is never in git:
   ```bash
   printf 'ACCOUNT=<the gcloud account>\n' > ~/carlink-backups/pc-backup.env
   ```
   `PROJECT=`, `ZONE=` and `INSTANCE=` lines are optional; production's are the defaults.
3. Run it once by hand. The first run downloads every photo (about 0.4 GB in Dec 2026). On a slow line, split it with `--max-mb 100`.
   ```bash
   bash ~/carlink-backups/bin/pull_backup.sh
   ```
   To rehearse first, run `--env staging --max-mb 20`. It copies some of staging's made-up data into `carlink-backups/staging/`.
4. Set the daily task (13:00; a run missed while the PC was off starts when it is next on). It runs only while you are signed in to Windows, so no password is stored:
   ```powershell
   powershell -ExecutionPolicy Bypass -File $env:USERPROFILE\carlink-backups\bin\install_task.ps1
   ```
   Turn it off with `-Remove`. Task Scheduler's "Last Run Result" is 0x0 for a good run.

Check it any time: `bash ~/carlink-backups/bin/pull_backup.sh --status`. It warns when the last good copy is over 3 days old.

## Restore from the PC copy (an incident)

1. **First, turn the daily task off** (`install_task.ps1 -Remove`), so a run against a broken or empty server can't change the copy. Look in `removed/` too: files deleted on the server in the last 30 days are there.
2. **The database:**
   - upload a copy with `gcloud compute scp <copy>.db instance-20261104-111232:/tmp/` (with `--project`, `--zone`, `--account`);
   - then follow `infra/RUNBOOK-rollback-restore.md`: `restore_test.sh` first, then `restore.sh --from /tmp/<copy>.db`, which is the owner's call.
3. **Photos and PDFs** (only if the volume itself is lost):
   - pack them with `tar -cf incidents.tar -C ~/carlink-backups/prod/files .`;
   - upload the tar, then unpack it into the data volume as root, with the stack stopped.

## Privacy and cost

- The copies hold customers' names, plates and photos. Keep them only in this folder:
  - not in OneDrive, a USB stick or email;
  - keep the PC locked, with Windows device encryption or BitLocker on.
- The PC keeps 30 database copies, as the server keeps 30 nightly ones. A file the server deleted stays 30 days in `removed/`, then is gone.
- A run killed half-way (the PC switched off) leaves a work folder. The next run deletes it first.
- **Cost:** the first run downloads the photos once. After that, about 1 MB a day (the database, only when there is a new nightly copy) plus new photos. That is internet egress from the VM: within Google's free allowance or a few cents a month.

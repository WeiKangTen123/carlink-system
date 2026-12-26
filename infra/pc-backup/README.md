# Carlink PC copy (the second copy of production's backup)

Production's nightly backup (`infra/backup.sh`) stays on the server, and the
case photos and PDFs exist only in the live data volume. If that disk or VM
is lost, both go together. The owner chose (26 Dec 2026) a copy on their own
PC instead of a paid cloud bucket. This folder does that, once a day:

```
server (read only)                          owner's PC
/root/.carlink-backup/.../nightly/  --1-->  carlink-backups/prod/db/       newest 30 copies, checked
data volume (photos, PDFs)          --2-->  carlink-backups/prod/files/    only new or changed files
                                            carlink-backups/prod/removed/  files the server no longer has, 30 days
```

- `pull_backup.sh` (runs on the PC, in Git Bash): one run.
  1. It asks the server for the newest nightly copy and a list of the volume's files.
  2. It downloads the copy and checks it: the same checksum as on the server, then SQLite's `integrity_check`, then its case count.
  3. It downloads only the files that are new or have changed (checksummed).
  4. Files the server deleted, by a user or by the retention rule, move to `removed/<day>/` and are deleted 30 days later.
- `server_part.sh`: the server's half. It is sent over ssh each run and deleted afterwards; it is never installed on the server.
  - It reads with `sudo -n`. It refuses any volume whose compose project isn't Carlink's (`infra`, or `carlink-staging` for `--env staging`).
  - It writes only its own work folder under `~/.carlink-pc-work/`, which it removes at the end. A folder left by a cut-off run goes after a day.
- `install_task.ps1`: the daily Windows task.

Exit 0 means the copy was made and checked. Exit 1 means it failed, and `status/last-failed.txt` says why. Logs are in `logs/`.

## Set up (once, on the owner's PC)

1. Make the folder **outside OneDrive**. Desktop, Documents and Pictures sync to Microsoft's cloud, and these copies hold customers' personal data. Then copy the three scripts from `master`:
   ```bash
   mkdir -p ~/carlink-backups/bin
   cp infra/pc-backup/pull_backup.sh infra/pc-backup/server_part.sh infra/pc-backup/install_task.ps1 ~/carlink-backups/bin/
   ```
2. Name the gcloud account the PC is signed in with. Only this file holds it; it is never in git:
   ```bash
   printf 'ACCOUNT=<the gcloud account>\n' > ~/carlink-backups/pc-backup.env
   ```
   `PROJECT=`, `ZONE=` and `INSTANCE=` lines are optional; production's are the defaults.
3. Run it once by hand. The first run downloads every photo, so it takes longer:
   ```bash
   bash ~/carlink-backups/bin/pull_backup.sh
   ```
   To rehearse first, run `--env staging`. It copies staging's made-up data into `carlink-backups/staging/`.
4. Set the daily task (13:00; a run missed while the PC was off starts when it is next on):
   ```powershell
   powershell -ExecutionPolicy Bypass -File $env:USERPROFILE\carlink-backups\bin\install_task.ps1
   ```
   Turn it off with `-Remove`.

Check it any time: `bash ~/carlink-backups/bin/pull_backup.sh --status`. It warns when the last good copy is over 3 days old.

## Restore from the PC copy

- **The database:**
  - upload a copy with `gcloud compute scp <copy>.db instance-20261104-111232:/tmp/` (with `--project`, `--zone`, `--account`);
  - then follow `infra/RUNBOOK-rollback-restore.md`: `restore_test.sh` first, then `restore.sh --from /tmp/<copy>.db`, which is the owner's call.
- **Photos and PDFs:**
  - pack `carlink-backups/prod/files/` with `tar -cf files.tar -C ~/carlink-backups/prod/files .`;
  - upload it, then unpack it into the data volume as root, with the stack stopped.
  - This is only needed if the volume itself is lost.

## Privacy and cost

- The copies hold customers' names, plates and photos. Keep them only in this folder:
  - not in OneDrive, a USB stick or email;
  - keep the PC locked, with Windows device encryption or BitLocker on.
- The PC keeps 30 database copies, as the server keeps 30 nightly ones. A file the server deleted stays 30 days in `removed/`, then is gone.
- **Cost:** the first run downloads the photos (about 0.4 GB in Dec 2026), then about 1 MB a day plus new photos. That is internet egress from the VM: within Google's free allowance or a few cents a month.

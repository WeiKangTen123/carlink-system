# Runbook: roll back a deploy, restore a backup

Plain steps for the two ways back. Run everything on the server as user
`weika`, from the staging clone (`/opt/carlink-staging`), unless it says
otherwise. Practise both on staging first (the drill at the end).

```
 Something is wrong after a deploy
        |
        |-- the CODE is wrong (errors, a broken page, a broken bot)
        |       -> 1. Roll back the code      (about 1 minute, no data lost)
        |
        '-- the DATA is wrong (damaged, or a one-time data step must be undone)
                -> 2. Restore a backup         (everything written since that
                                                copy is lost: the owner decides)
```

------

## 1. Roll back the code

### It may already have happened

A production deploy whose smoke check fails rolls back **by itself**
(`deploy.sh`, since 26 Nov 2026). Its last lines say which:

| Exit | What the screen says | What it means | What you do |
|---|---|---|---|
| 0 | `smoke: PASS` | the new release runs and passed | nothing |
| 3 | `ROLLED BACK: production runs <old> again, smoke PASS` | the new release failed; the old one runs again and passes | tell the owner; fix the release; test again from the start |
| 4 | `AUTO-ROLLBACK FAILED` or `BUT ITS SMOKE FAILED TOO` | production may be broken | act now: section "By hand" below, then 3 |
| 2 | `DEPLOYED, BUT A SMOKE CHECK FAILED` | staging, or production with `--no-auto-rollback` | look at the FAIL lines; roll back by hand if needed |

The database is **not** restored by a rollback. If the failed release ran a
one-time data step (its pull request says so), see section 2.

### By hand

1. Find the previous commit: `previous=` in `/opt/carlink-system/.deployed`,
   or the deploy log: `tail -n 5 ~/carlink-deploy.log`.
2. Deploy it:

   ```bash
   bash /opt/carlink-staging/infra/deploy.sh --env prod --ref <previous commit> --fast-lane "rollback"
   ```

   - It backs up first, checks out the old commit (the api and bot code is
     bind-mounted, so the code changes with it), and starts that commit's
     **kept images** (`carlink-api:<first 12 of the commit>`, the last 3
     releases are kept): no build, about a minute.
   - If the images are gone (older than 3 releases, or from before
     26 Nov 2026), it says `building` and builds them (about 5 minutes).
3. Check: `smoke: PASS` at the end, then again 5 minutes later:

   ```bash
   bash /opt/carlink-staging/infra/deploy.sh --env prod --smoke-only
   ```

Staging is the same with `--env staging` and no `--fast-lane`.

### What to check after a rollback

- [ ] `smoke: PASS`, and `second look: PASS` (restarts, health, logs 2 minutes on)
- [ ] `bash infra/compose.sh prod ps`: every container `Up ... (healthy)`
- [ ] sign in on https://carlink.34-16-92-98.sslip.io, open the case list and one case, download one PDF
- [ ] the Telegram bot answers `/start`
- [ ] `tail -n 3 ~/carlink-deploy.log`: the rollback is recorded
- [ ] tell the owner, in simple words: what went wrong, what runs now

------

## 2. Restore a backup

Only when the **data** is wrong. Everything written after the copy was made
(new cases, edits, sign-offs) is lost. For production that is **the owner's
call**: get a written "yes, restore" first.

### Which copy

```bash
sudo ls -l /root/.carlink-backup/local/
```

| Name | Made by | Kept |
|---|---|---|
| `carlink-predeploy-<UTC time>.db` | every production deploy, just before it | the last 20 |
| `carlink-nightly-<UTC time>.db` | the 03:30 (Malaysia) cron | the last 30 |
| `carlink-weekly-<UTC time>.db` | the first nightly of each week | 12 weeks |
| `carlink-prerestore-<UTC time>.db` | `restore.sh`, before each restore | never deleted |
| `carlink-<UTC time>.db` | before 26 Nov 2026 | never deleted |

The time is UTC (Malaysia is UTC+8). To undo a release's data step, take the
`predeploy` copy made just before that release (the deploy log's `backup=`
says which).

Not sure a copy is good? Test it first, changing nothing:

```bash
sudo bash /opt/carlink-system/infra/restore_test.sh /root/.carlink-backup/local/<name>
```

### Restore production

```bash
bash /opt/carlink-staging/infra/restore.sh --env prod \
    --from /root/.carlink-backup/local/<name> --yes-really
```

It does, in order:

1. checks the copy (integrity, it is Carlink's) on a private work copy --
   nothing changes if it fails;
2. takes the deploy lock, stops `carlink_api` and `carlink_telegram_bot`;
3. keeps a **safety copy** of the database as it is now
   (`carlink-prerestore-<time>.db`, printed);
4. writes the copy in (SQLite's own backup, all or nothing), checks it;
5. starts the two containers again, restarts nginx, runs the smoke checks;
6. writes a line in `~/carlink-deploy.log` and `/opt/carlink-system/.restored`.

It ends with `DONE ... smoke PASS` (exit 0), or `RESTORED, BUT THE SMOKE
FAILED` (exit 2: look now). Both print the **undo** command: a restore from
the safety copy.

### What to check after a restore

- [ ] `DONE ... smoke PASS`
- [ ] the case count it printed is what you expected from that copy
- [ ] sign in, open the case list: the cases of that day are there, later ones are not
- [ ] the Telegram bot answers
- [ ] Settings > Company still shows the last backup
- [ ] tell the owner: which copy, from when, what was lost
- [ ] keep the safety copy until the owner is happy

People's own AI keys are sealed with `ai-keys.secret` in its own volume, which
a restore on the same server doesn't touch: nothing to do. Moving to another
server: see the header of `infra/backup.sh`.

------

## 3. The drill (staging, once, then now and then)

Staging holds only test data, so it is the place to practise. Never put a
production copy into staging: `restore.sh` refuses it.

```bash
cd /opt/carlink-staging
# a) a copy of staging's database now
bash infra/restore.sh --env staging --snapshot
#    -> /root/.carlink-backup/staging/carlink-staging-<time>.db
# b) change something on staging (e.g. make a test case on the website)
# c) restore the copy
bash infra/restore.sh --env staging --from /root/.carlink-backup/staging/carlink-staging-<time>.db
#    -> DONE ... smoke PASS; the test case from b) is gone
# d) a code rollback and forward again
bash infra/deploy.sh --env staging --ref <the commit before>   # kept images: no build
bash infra/deploy.sh --env staging --ref <the current commit>
```

Write the result in the deploy log (both scripts already add their own
lines) and tell the owner: "restore drill on staging: PASS, <date>".

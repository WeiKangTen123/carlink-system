# Runbook: roll back a deploy, restore a backup

Plain steps for the two ways back. Run everything on the server as user
`weika`, from the staging clone (`/opt/carlink-staging`), unless it says
otherwise, and **inside tmux** (`tmux new -s deploy`; after a dropped
connection, `tmux attach -t deploy`): a deploy, its rollback or a restore
must never stop half-way. Practise both on staging first (the drill at the
end).

```
 Something is wrong after a deploy
        |
        |-- the CODE is wrong (errors, a broken page, a broken bot)
        |       -> 1. Roll back the code      (about 1 minute, no data lost)
        |
        |-- the release CHANGED THE DATA and is broken (deploy.sh exit 5)
        |       -> 1b. Decide: fix forward, or roll back AND restore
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
| 2 | `DEPLOYED: every hard check passed, but there are WARNINGS` | production runs the new release; log lines (ERROR / Traceback), the smoke account's name, the certificate or the nightly backup need a look | read the WARN lines (the certificate and the nightly backup are never the release's: "Other WARN lines" below, no going back). Going back? Read the `data:` line first: `same` or `additive ...` -> by hand (below); anything else -> 1b (the screen then prints 1b's two commands, not a rollback command) |
| 2 | `DEPLOYED, BUT A SMOKE CHECK FAILED` | staging, or production with `--no-auto-rollback`, a redeploy of the same commit, or no release recorded as passing to go back to | look at the FAIL lines. Going back? The `data:` line first, as above |
| 3 | `ROLLED BACK: production runs <old> again, smoke PASS` | the new release failed; the last good one runs again and passes. If it says `ADDED TO THE SCHEMA`, the failed release's new tables/columns/indexes/views stay in the database (harmless to the old code) | tell the owner; fix the release; test again from the start |
| 4 | `AUTO-ROLLBACK FAILED` or `BUT ITS SMOKE FAILED TOO` | production may be broken | act now. `AUTO-ROLLBACK FAILED`: read its `data:` line first (`same` / `additive ...` -> "By hand" below; anything else -> 1b, as the banner says), and if it says `STOPPED NOW`, run the start commands it prints |
| 5 | `... BUT THIS RELEASE CHANGED THE DATA` or `... BUT WHETHER IT CHANGED THE DATA CAN'T BE TOLD` | the new release failed, and it changed the data (or a container couldn't be stopped, or the marks couldn't be read): NOT rolled back; what was running runs again (the banner says if something didn't start: start it as it says) | section 1b |
| 129 / 130 / 143 | `THE RUN ENDED BETWEEN THE STOP OF THE FAILED RELEASE AND THE ROLLBACK` | the run was killed after it stopped the new api and bot, before the old release started: it started them again (or says `STOPPED NOW` and how) | as the banner says; then a rollback by hand, or 1b |

What rolls back by itself: containers down or restarted, a container
healthcheck "unhealthy", the in-container smoke (database, storage, signed-in
pages, a PDF), the HTTP checks. Log lines alone never do: live users cause
ERROR lines too.

Before it rolls back, it readies the old release's images, **stops the new
api and bot** whatever their state (one between a crash and its restart
too) and checks they really are stopped (a one-time step still running is
cut off, and SQLite undoes it), then compares the database with just before
the new release started. From that stop until the old release has started,
a dropped connection (a terminal's hang-up, or the closed output of a plain
`ssh host 'bash ...'` or a pipe) or a Ctrl-C doesn't end the run, and any
other end of it (a kill, a failed checkout) starts the stopped api and bot
again -- only on exactly their own code (a checkout cut off half-way: it
says how instead). Still run it inside tmux: a hung `docker stop` can only
be ended from another window (kill that `docker stop`).

| What it finds | What it does |
|---|---|
| nothing changed (an index that is there and only asserted again counts as nothing) | rolls back |
| only additions: new tables, new columns, plain (not UNIQUE) indexes, views | rolls back, and lists them loudly (older code ignores them; they stay) |
| a new one-time step (`upgrade:*` mark); anything dropped or changed (a table, a column's type, default or key, an index); a new UNIQUE index or a new trigger on a table that was there (the old code's writes may fail or be changed); a table rebuilt with another definition (a CHECK, a UNIQUE, a default); a container that couldn't be stopped; or it can't read the marks | NOT rolled back: what was running starts again, exit 5 (1b) |

Not seen: a data fix that rewrites rows without a `_once` mark (a new
`_DATA_FIXES` line, a new shape of the report JSON). Data changes must go
through `_once` steps (`reports/db.py`), so this check sees them.

The database is **not** restored by a rollback.

### By hand

1. Find the commit to go back to, in `/opt/carlink-system/.deployed`:
   - `previous=` is where a rollback goes: the last release that passed
     before the one running now;
   - `last_good=` is the last release that passed its smoke (the running
     one, when it did) -- after an exit 5 or 2, go there, not to the one
     still running;
   - after an automatic rollback, `rolled_back_from=` is the release that
     **failed**: never deploy that one again by mistake.

   Or the deploy log: `tail -n 5 ~/carlink-deploy.log`.
2. Deploy it:

   ```bash
   bash /opt/carlink-staging/infra/deploy.sh --env prod --ref <previous commit> --fast-lane "rollback"
   ```

   - It backs up first, readies the old release's **kept images**
     (`carlink-api:<first 12 of the commit>`; the last 3 releases are kept,
     and the images a release ran with are kept when the next one is
     deployed), then checks out the old commit and starts it straight away
     (the api and bot code is bind-mounted, so the code changes with it):
     no build, about a minute.
   - If the images are gone, it says `building` and builds them in a copy
     of the commit first (about 5 minutes; the running release is not
     touched meanwhile).
   - **The data check.** Every production start keeps the data's
     fingerprint from just before it, beside the record
     (`/opt/carlink-system/.data-before-<first 12 of the commit>.json`: the
     running release's and the last good one's always, plus the 2 newest
     others). A deploy of any release other than the running one compares
     the data now with that release's own fingerprint when it ran here
     before (everything that changed since it last ran), else the running
     release's. Going back (a release that doesn't contain the running one)
     it also checks, with no kept file needed, that every one-time step,
     UNIQUE index and trigger in the data that the running release's code
     names is named by the release coming in too -- so a rollback three or
     more releases back is checked as well. One that neither release's code
     names counts as unknown when its name was added or removed in the code
     between them (a step retired since the release coming in); one retired
     before it is left out:
     - `the same as before` or `only additions to the schema` (new tables,
       columns, plain indexes): it goes on;
     - changed, and **the release coming in knows the change**: its code
       names the one-time step, the UNIQUE index or the trigger (a release
       that carries the same step, merged, squashed or cherry-picked), or it
       contains the release that made any other change: it goes on
       (`knows those changes`);
     - changed, and it **doesn't know** (a release from before the change,
       or a **revert** of the release that made it): **REFUSED** -- go to
       1b. Only for 1b's "go back": add `--data-changed-ok`;
     - not kept (a release started before this check existed, or after a
       restore) or can't be read: a WARNING, and it goes on -- then look
       yourself: the running release's `data=` in `~/carlink-deploy.log`,
       and its notes. Going back with no fingerprint of its own, a loud
       WARNING says what was checked (the names) and what wasn't; if the
       data couldn't be read, it says `NOT checked: the data couldn't be
       read` -- nothing was checked: look yourself, as above.
     - Its limits (it errs on the side of refusing):
       - a **forward** release that drops or renames a step (or UNIQUE
         index) the running release just ran is refused like a revert.
         Keep retired step names in `reports/db.py` (a comment naming them
         is enough). Otherwise `--data-changed-ok`, and then **no** restore
         (the restore is only for going back);
       - the names are matched anywhere in `apps/bot-service/app`, comments
         included: a partial revert that leaves a comment naming the step
         passes. Revert whole PRs;
       - a name neither release names is looked for in git's history
         between them as a whole name (a longer name that contains it,
         such as `foo_v10` for `foo_v1`, doesn't count). Like the other
         checks it matches comments too: a comment naming a retired step,
         added or removed between them, counts (refused). Check, then
         `--data-changed-ok`;
       - other changes (a table rebuilt, a column dropped) need the release
         coming in to contain the one that made them: a squash of a
         fast-lane commit that rebuilt a table is refused. Check, then
         `--data-changed-ok`.
   - **The automatic rollback** checks the same when it goes back past a
     failed release that stayed (to the last good one): a step or UNIQUE
     index that release doesn't know, or its fingerprint not kept -> exit 5,
     a person decides.
   - **The stop before the checkout.** Going back (a release that doesn't
     contain the running one), or away from a release that didn't pass its
     smoke, it stops the running api and bot right before the checkout (a
     one-time step still running is cut off: nothing can commit after the
     check), checks the data again, and only then checks out and starts. If
     the second check refuses, it starts them again and nothing changed.
     The dashboard and nginx keep running; the api is down for that minute.
3. Check: `smoke: PASS` at the end, then again 5 minutes later:

   ```bash
   bash /opt/carlink-staging/infra/deploy.sh --env prod --smoke-only
   ```

Staging is the same with `--env staging` and no `--fast-lane`.

### 1b. When the release changed the data (exit 5)

The release ran a **one-time data step** (an `upgrade:` mark is new in the
database), or **dropped or changed** something in the schema (a new UNIQUE
index or trigger on an old table counts), or the marks couldn't be read
(the deploy warned about that before the start), or its api or bot couldn't
be stopped for the check. Old code on new data can write wrong data that
stays wrong (a later fixed release won't run the step again). So
`deploy.sh` stopped without rolling back: what was running was started
again and keeps running (the banner says so, or says what didn't start and
how to start it), and the banner names what changed, the last good release
(`--ref` in its first command) and the pre-deploy copy. The same advice is
printed after an exit 2 or 4 whose `data:` line isn't `same` / `additive`.
Tell the owner, then choose:

- **Fix forward** (usually best): a fixed release that **keeps** the data
  step (or the index), through staging as always. Production keeps running
  the failed release meanwhile. A plain `git revert` of the release is not
  fixing forward but going back: its code lacks the step, and `deploy.sh`
  refuses it like any other going back.
- **Go back** (the owner's call: everything written since the pre-deploy
  copy is lost):
  1. roll the code back, with no automatic rollback of its own (the old
     code may fail its smoke on the new data until step 2), saying you know
     the data changed (without `--data-changed-ok` the data check refuses):
     `bash /opt/carlink-staging/infra/deploy.sh --env prod --ref <previous> --fast-lane "rollback" --no-auto-rollback --data-changed-ok`;
  2. straight after, restore the pre-deploy copy the banner named
     (section 2): `bash /opt/carlink-staging/infra/restore.sh --env prod --from <that copy> --yes-really`.

  In this order: the restored copy then runs under the old code it was made
  with, and the new release's start (which would re-run its data step on
  the restored copy) isn't involved.

### If the smoke says the smoke account can't be used

`in-container smoke: the smoke account can't be used`: an account made
before 26 Nov 2026 (not by the smoke check) holds the username
`deploy-smoke` or the email `deploy-smoke@carlink.invalid`; the lines above
say which. This is not the release's fault, and it never rolls back -- but
**until it is fixed the signed-in checks don't run**, so a release that
breaks signing in would not be rolled back. In Settings > Users, change that
account's username (or email, as the message says), then
`deploy.sh --env prod --smoke-only`.

### Other WARN lines

These are never the release's fault: they never roll back, and going back
never fixes them. Production shows `WARN` (exit 2); staging shows only a
`WARNING`.

- `WARN  <name>'s certificate ends in <n> day(s)` (or `RENEW NOW`, or `has ENDED`), `couldn't read <name>'s certificate` or `no active certbot timer`: certbot renews at 30 days left, so the renewal is failing. Production's certificate is Solv's too, so tell the owner, who decides how to renew it. Never run `certbot` (not even `--dry-run`) or reload nginx from here. Look: `systemctl list-timers | grep certbot`.
- `WARN  the certificate 127.0.0.1:443 serves for <name> is NOT for <name>`: the host nginx answered with another site's certificate (its site for the name missing or renamed). Tell the owner (nginx is shared with Solv); never reload nginx from here. Look: `curl -sv -o /dev/null https://<name>/ 2>&1 | grep -iE 'subject|issuer|expire'`.
- `WARN  the newest nightly backup copy is <n> hours old` or `no nightly backup copy`: the 19:30 UTC cron line (03:30 Malaysia) made no copy (a deploy's own pre-deploy copy doesn't count). Look: `crontab -l | grep carlink`, then `tail -n 20 ~/carlink-backup.log`. Then tell the owner.
- `WARN  the newest nightly backup copy is dated <n> hour(s) in the FUTURE`: the VM's clock or that copy is wrong, so whether the cron line still runs can't be told. Look: `date -u`, then as above. Then tell the owner.
- `WARNING: disk at <n>%: the Docker build cache is NOT pruned` (from 70%; the exit code stays as it is): the build cache is shared with Solv and Xero, so the owner decides whether to clear it (`docker system df` shows its size). A deploy prunes nothing that isn't Carlink's own, and leaves Carlink's untagged images it can't be sure of (README "Images per release"); the owner may remove those by id after `docker image inspect -f '{{.Created}} {{.Config.Labels}}' <id>`.

### What to check after a rollback

- [ ] `smoke: PASS`, and `second look: PASS` (restarts, health, logs 2 minutes on)
- [ ] `bash infra/compose.sh prod ps`: every container `Up ... (healthy)`
- [ ] sign in on https://carlink.34-16-92-98.sslip.io, open the case list and one case, download one PDF
- [ ] the Telegram bot answers `/start`
- [ ] `tail -n 3 ~/carlink-deploy.log`: the rollback is recorded
- [ ] rolled back to a release before v2026.11.30.1 (the retention clean-up)? Follow section 4 while rolled back and before rolling forward
- [ ] tell the owner, in simple words: what went wrong, what runs now

### Rolling back from step 3C (the admin queue) to 3B

The 3C release only adds (tables `component_aliases` and
`component_copies`, column `components.text_history`), so the code rollback
above is enough. What the
older 3B code then does with rows an admin decided under 3C (no data is
lost; a roll forward again picks them up as they are):

- it lets anyone put a merged, rejected or retired component's key on a
  case (3B only checks "pending"); the admin queue isn't there to decide
  more until 3C is back;
- deleting a case no longer deletes its rejected components (3B deletes
  only pending ones);
- approved components and other names stop showing in search, and a row's
  "renamed / merged" notes go (the 3B dashboard doesn't know them).

To undo an admin decision itself, use the queue's own **Roll back to here**
(a library version, not a release), never a database restore. It never
brings back a part (or its other names) that went with a deleted case, nor
a text removed for privacy: the page says how many it couldn't put back
("went with a deleted case"). That is on purpose (PDPA).

A "Copies found elsewhere" list still open when 3C is rolled back stays in
`component_copies` (ids only, no text); 3B never reads it, and the list is
there again after a roll forward. Nothing on it was changed.

### Rolling back from step 3D (seed from the price book) to 3C

3D adds no table or column (the seeds are `components` rows with source
`seed`, other names of kind `wording`, `queue_decisions` rows "seeded"), so
deploy.sh says "same" and the code rollback above is enough. What the older
3C code then does with seeded parts (nothing is lost; a roll forward again
picks them up as they are):

- **Take seeds out with Retire, not with "Roll back to here".** 3C's
  rollback doesn't know the "seeded" decision: rolling back to a version
  before a seeding switches the seeds' other names off but leaves the seeds
  themselves approved, in search. To take a seed out while 3C runs, press
  **Retire** on its card under "In the library" (one decision each). After a
  roll forward to 3D, "Roll back to here" works on seedings again.
- every account sees the seeds and their other names in search again (3C
  has no "staff only" rule for them), so after a rollback past 3D tell the
  owner, and retire the seeds if the rollback is to last;
- the seed page is gone (the 3C dashboard doesn't have it), and the
  versions list shows each seeded part as its own line, not reversible.

Rolled back further, to 3B (3C and 3D undone together): the 3C notes above
apply; the seeds, like every approved component, leave search until 3C is
back.


### Rolling back from step 4A (fittings to renew) to 3D

4A adds no table or column (the ticks ride on the draft's damage items as
`fittings`; on a filed case they are Annex A lines with `kind: "fitting"`;
unticked kit lines are remembered in the case's `dismissed_lines`; accuracy
rows are VERSION 4), so until anyone saves a tick deploy.sh says "same"
and rolls back on its own.

**deploy.sh refuses with "doesn't know: 4a-fittings-used"** once anyone
has saved a tick (the app writes the mark `upgrade:4a-fittings-used`;
a failed later release still rolls back to 4A on its own): fix forward;
going back to 3D anyway is the owner's call after you tell them what the
list below loses -- then rerun with `--data-changed-ok` and do NOT restore
a backup for this mark alone (it only records that 4A was used; restoring
would lose every case since the copy).

Nothing crashes, but the older 3D code quietly loses or changes some of
what people did under 4A:

- **Unfinished drafts lose their ticks.** The old autosave drops the
  `fittings` on each damage item and the old filing files the case without
  them; nobody is told. Before rolling back, if you can, ask anyone mid-
  intake to file first. After it, tell the owner which drafts were open
  (the case list's drafts): their fittings must be added again on Annex A.
- **Filed cases keep their fitting lines** (they print as ordinary lines),
  but any Annex A save under the old code takes `kind: "fitting"` off
  them for good. After a roll forward the checklist still finds them (by
  their condition, Necessary / Serviceable), but the AI-accuracy record
  then counts them as lines the machine wrote, not a person's.
- **An unticked kit fitting comes back** at the next re-sync (the old code
  doesn't read `dismissed_lines`). The list is kept: after a roll forward
  the line stays off again.
- **A part's own Annex A line can go missing.** In 3D (and 3B on production
  today) a fitting line under a part -- ticked in 4A, or added with 3B's
  "Add new component" -- stops the part's own unpriced line from being
  made again: after the next tab-1 edit or Prefill only the fittings
  print. Check Annex A of every case edited while the old code ran; add the
  part's line back by hand, or roll forward (4A's next re-sync makes it).
- **AI-accuracy rows of VERSION 4** (cases signed off under 4A): the old
  admin page reads them, its totals mixing the two meanings of "added".
  The old `backfill_ai_accuracy.py` remakes them as VERSION 3 (fittings
  counted as misses again). After a roll forward to 4A, remake them once:
  `docker exec carlink_api python scripts/backfill_ai_accuracy.py --apply`
  (a dry run first, without `--apply`; case ids and counts only).

Tell the owner, in simple words, after any rollback past 4A: which drafts
lose their ticks, and that the fitting lines of filed cases stay. Rehearse
this rollback on staging before 4A reaches production (the owner's rule:
a written and practised rollback).

### Rolling back from step 4B (learned links, shadow) to 4A

4B adds one derived table, `learned_links` (counts and part keys only,
rebuilt from the part observations; no one-time data step), and three
`app_settings` rows: `learned_links_build`, `learned_links_dirty` and
`learned_links_practice_refs` (CL numbers only). Nothing in 4A reads them.
But the 4A code never updates the table either: a case deleted or reopened
later would leave its counts -- and an Other name or fitting wording typed
in it -- in the table. So **right after any rollback past 4B, empty it**
(on the old release; harmless when the switch was never on):

```bash
docker exec -i carlink_api python - <<'EOF'
from sqlalchemy import text
from app.reports.db import engine
with engine.begin() as conn:
    conn.execute(text("DELETE FROM learned_links"))
    conn.execute(text("DELETE FROM app_settings WHERE key IN ('learned_links_build', 'learned_links_dirty')"))
print("learned links emptied")
EOF
```

Keep `learned_links_practice_refs` (numbers only; a roll forward uses it
again). After a roll forward to 4B, the start-up sweep rebuilds the table
if `LEARNED_LINKS_REBUILD` is on.

### Rolling back from step 4C (Measure, link switches) to 4D

4C adds one table, `link_switches` (one row per switch change: the pair's
part keys, who as an account id, when, a reason code, the auto-pause's
counts; no case data), one `app_settings` row, `link_switches_auto_pause`
(the last auto-pause run's counts), and fills the knowledge stamp's
`library` (a number) and two new keys, `learned_links` and `kits` (null).
The older code ignores all of them: nothing to empty, no case to fix. A
switch made under 4C has no effect on the old code's admin pages (it never
read them); after a roll forward it applies again at once. Learned links
are in shadow either way, so no surveyor sees a difference.

### Rolling back past the L1 rule switches

The L1 rule switches add one table, `l1_rule_switches` (one row per switch
change: the rule such as `L1:rear-bumper>beam`, who as an account id, when,
a reason code; no case data), and, while `L1_RULE_SWITCHES` is on, one new
key in the knowledge stamp, `l1_off` (the rules switched off, sorted), and
one in the detection profile, `l1_rule_switches: on` (a new profile id).
The older code ignores the table and the key: nothing to empty, no case to
fix, no data step. What changes for surveyors: on the older code every L1
rule is suggested and checked again, including any an admin switched off.
After a roll forward the switches apply again at once (the rows are kept).
Measure's "versions side by side" groups runs by their stamps, so runs made
before and after the rollback stay apart.

### Rolling back past the non-root api and bot (S-M7)

From this release the api and the bot may run as the image's `carlink` user
(10002:10002; `CARLINK_RUN_AS=carlink` in the stack's `infra/.env`;
infra/README.md "Non-root api and bot").

- **Going back to a release from before it**: nothing to do for the data.
  That release's compose names no user, so its image's own (root) runs it:
  root reads and writes the carlink user's files, and deploy.sh skips the
  ownership step for it. Leave `CARLINK_RUN_AS` as it is (the old compose
  ignores it). If staging runs as carlink meanwhile, its AI calls are
  refused until production is forward again (deploy.sh warns; production
  is not affected) -- or set staging back to `CARLINK_RUN_AS=root` and
  `bash /opt/carlink-staging/infra/compose.sh staging up -d`.
- **Rolling forward again**: deploy.sh's ownership step runs before the
  start and fixes what the root release wrote meanwhile (owners only, never
  contents). The smoke's "runs as carlink" and in-container data lines
  must say ok. **Roll forward only with a deploy.sh from this release or
  newer** (`git -C <checkout> show <commit>:infra/deploy.sh | grep -q storage_owner`):
  an older deploy.sh (e.g. the staging checkout still at the old release
  after a rollback) checks out the new compose file and starts carlink with
  **no step**. The smoke does not always catch it: root-written files the
  app can still replace count as usable; only root-owned folders fail it
  (staging, 29 Dec 2026: 2 root files left, smoke PASS, no "runs as" lines
  and no `storage-owner` lines in the deploy log). So after a roll forward
  from an old checkout, **run the same deploy once more** (the checkout now
  holds the new deploy.sh; its step fixes what root wrote), then check
  `sudo find <volume> ! -user 10002 | wc -l` prints 0. If only an older
  deploy.sh is at hand and you can't run it twice, set `CARLINK_RUN_AS=root`
  first.
- **Back to root without a code rollback** (the switch alone): set
  `CARLINK_RUN_AS=root` in `infra/.env`, then
  `bash infra/compose.sh <env> up -d` (production: from a clone at a
  reviewed commit, as always); the smoke then says "runs as root".
- **The ownership step failed during a deploy**: the api and bot started as
  root, as before (production: a WARN, exit 2; staging: FAIL). Nothing was
  lost. Read its `storage-owner: FAIL` lines (they name areas, not files),
  fix, deploy again -- or set `CARLINK_RUN_AS=root` until then. To see
  which entries aren't right, on the server, as root (**their output holds
  case names and plates: look at it on the server, never paste or copy it
  into chat, a ticket or a PR**):

      # the data volume (secrets: /app/secrets instead of /app/storage)
      v=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/storage"}}{{.Source}}{{end}}{{end}}' carlink_api)
      sudo find "$v" ! -user 10002 -printf '%m %u:%g %p\n' | head -50
      # the shared AI folder
      sudo find /opt/carlink-ai-shared \( ! -group 10002 -o -type d ! -perm 2770 -o -type f ! -perm 660 \) -printf '%m %u:%g %p\n'

  (`carlink_staging_api` for staging.)
- **"the shared AI folder was LEFT ALONE"** (the step's WARN): the folder
  mounted as the shared AI folder isn't laid out as one (something other
  than `day/ window/ locks/ allowance/` and their quota files, an exec bit,
  a symlink): nothing there was changed; the api and bot still start as
  carlink. If it shows in production, set `CARLINK_RUN_AS=root` again at
  once ("Back to root without a code rollback" above). Before switching
  any stack on, look at the names on the server -- `sudo ls -laR
  /opt/carlink-ai-shared` -- and never paste them anywhere: only `day/v1-<hash>.json`, `window/v1-<hash>.json`,
  `locks/v1-<hash>.lock`, `allowance/days.json|.lock` and `.<name>.<x>.tmp`
  belong there. Also check which folder was mounted: `deploy.sh` takes
  `CARLINK_AI_SHARED_DIR` from the shell that runs it (unset =
  `/opt/carlink-ai-shared`) and passes it to compose itself, overriding
  any value in `infra/.env` -- `echo "${CARLINK_AI_SHARED_DIR-unset}"` in
  that shell.
- **The smoke's shared AI folder WARN** (exit 4: production WARN with no
  rollback, staging FAIL): this stack can't read or write some of the
  shared folder -- the other stack's files (a root release from before
  S-M7) or its modes, not this release. Production's AI uses its own
  window for them meanwhile. `bash infra/compose.sh <env> up -d` runs the
  step again (or the other stack's next deploy does).
- **A restore** keeps the live database file's owner (restore.sh), so the
  carlink user keeps writing it; `--smoke-only` afterwards checks it.

------

## 2. Restore a backup

Only when the **data** is wrong. Everything written after the copy was made
(new cases, edits, sign-offs) is lost. For production that is **the owner's
call**: get a written "yes, restore" first.

### Which copy

```bash
sudo ls -lR /root/.carlink-backup/local/
```

| Where | Made by | Kept |
|---|---|---|
| `local/v2/predeploy/carlink-predeploy-<UTC time>.db` | every production deploy, just before it | the last 20 |
| `local/v2/nightly/carlink-nightly-<UTC time>.db` | the 03:30 (Malaysia) cron | the last 30 |
| `local/v2/weekly/carlink-weekly-<UTC time>.db` | the first nightly of each week | 12 weeks |
| `local/v2/prerestore/carlink-prerestore-<UTC time>.db` | `restore.sh`, before each restore | never deleted |
| `local/v2/failed/carlink-<kind>-<UTC time>.db` | `backup.sh`, when its new copy FAILED `integrity_check` (kept for a look, never a restore source: `restore.sh` refuses it) | its newest 3 |
| `local/carlink-<UTC time>.db` | before 26 Nov 2026 (and an older backup.sh) | the old rule: its newest 14 |

The time is UTC (Malaysia is UTC+8). To undo a release's data step, take the
`predeploy` copy made just before that release (the deploy log's `backup=`
and `.deployed`'s `backup=` say which).

Not sure a copy is good? Test it first, changing nothing:

```bash
sudo bash /opt/carlink-system/infra/restore_test.sh /root/.carlink-backup/local/v2/predeploy/<name>
```

It FAILs a copy with fewer than half of the cases live has now. A copy from
before most of today's cases: add `--min-reports N` (N = the cases you expect
in it; 0 = no minimum). With `--min-reports` it also works while the live api
is down.

### Restore production

Run it **inside tmux**, so a dropped SSH connection can't stop it half-way:

```bash
tmux new -s restore
bash /opt/carlink-staging/infra/restore.sh --env prod \
    --from /root/.carlink-backup/local/v2/predeploy/<name> --yes-really
```

It does, in order:

1. checks the copy (integrity, it is Carlink's, and **whose** it is: the
   stack is marked inside every database since 26 Nov 2026) on a private
   work copy -- nothing changes if it fails. It refuses a staging copy, and
   any file inside a Docker volume;
2. takes the deploy lock (no deploy, nightly backup or by-hand `compose.sh
   up` meanwhile), stops `carlink_api` and `carlink_telegram_bot`;
3. keeps a **safety copy** of the database as it is now
   (`local/v2/prerestore/carlink-prerestore-<time>.db`, printed);
4. writes the copy in (SQLite's own backup, all or nothing), checks it. A
   busy database ("locked") is not replaced: it stops, nothing restored;
5. starts the two containers again, restarts nginx, runs the smoke checks;
6. writes a line in `~/carlink-deploy.log` and `/opt/carlink-system/.restored`.

It ends with `DONE ... smoke PASS` (exit 0), or `RESTORED, BUT THE SMOKE
FAILED` (exit 2: look now). Both print the **undo** command: a restore from
the safety copy.

**If it was killed hard** (the VM rebooted, `kill -9`) after step 2, the
two containers stay stopped (Docker doesn't restart a container stopped by
hand). Start them again:

```bash
docker start carlink_api carlink_telegram_bot; docker restart carlink_nginx
bash /opt/carlink-staging/infra/deploy.sh --env prod --smoke-only
```

The database is then either the old one or the restored one, never half of
each (the restore is one transaction); the case count in the smoke and
Settings shows which.

### What to check after a restore

- [ ] `DONE ... smoke PASS`
- [ ] the case count it printed is what you expected from that copy
- [ ] sign in, open the case list: the cases of that day are there, later ones are not
- [ ] the Telegram bot answers
- [ ] Settings > Company still shows the last backup
- [ ] tell the owner: which copy, from when, what was lost
- [ ] keep the safety copy until the owner is happy
- [ ] the copy is from before a retention `on` run? See section 4 ("Restoring a copy made before an `on` run")

People's own AI keys are sealed with `ai-keys.secret` in its own volume, which
a restore on the same server doesn't touch: nothing to do. Moving to another
server: see the header of `infra/backup.sh`.

A restore removes `deploy.sh`'s kept data fingerprints of that stack
(`.data-before-*.json` beside `.deployed`): they described the database
before the restore. The next deploy of another release then warns that it
can't compare the data instead of refusing wrongly; the deploy after it has
a fingerprint again.

------

## 3. The drill (staging, once, then now and then)

Staging holds only test data, so it is the place to practise. Never put a
production copy into staging: `restore.sh` refuses it (by the stack mark
inside the copy, its name and its folder).

```bash
tmux new -s drill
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

### The rollback rehearsal (`--rehearse-rollback`)

Staging normally never rolls back by itself and never compares its data.
With `--rehearse-rollback` (staging only; refused on production) a staging
deploy does what production does -- on staging's own volume
(`carlink-staging_bot_data`) and containers (`carlink_staging_*`) only:
the data fingerprint around each start, the stop / compare / roll back
after a failed smoke (exit 3 / 4 / 5), and the check of a deploy of
another release (refused, or `--data-changed-ok`). Production's checkout,
volume and containers are never touched.

Two throwaway releases, each made to fail its smoke on purpose, on
branches that are never merged and are deleted after (from a clone on
your PC, not the server's):

```bash
git switch -c rehearsal/add-column <the commit staging runs>
#   apps/bot-service/app/reports/db.py, _ADDED_COLUMNS: add
#       ("ai_runs", "rehearsal_note", "VARCHAR"),
#   apps/bot-service/app/ops/smoke.py, first line of main():
#       print("smoke: FAIL  rehearsal: this release fails on purpose"); return 1
git commit -am "rehearsal: adds a column, fails its smoke (never merge)"
git switch -c rehearsal/once-step <the commit staging runs>
#   apps/bot-service/app/reports/db.py, the end of init_db():
#       _once("rehearsal_step_v1", lambda db: "rehearsal")
#   apps/bot-service/app/ops/smoke.py: the same failing first line
git commit -am "rehearsal: a one-time step, fails its smoke (never merge)"
git push origin rehearsal/add-column rehearsal/once-step
```

Then on the server, inside tmux, from `/opt/carlink-staging`:

```bash
bash infra/restore.sh --env staging --snapshot                      # a copy to put back after
bash infra/deploy.sh --env staging --ref <the commit staging runs> --rehearse-rollback
#   -> smoke PASS (the last good release, its data kept)
bash infra/deploy.sh --env staging --ref rehearsal/add-column --rehearse-rollback
#   -> data: additive column ai_runs.rehearsal_note; ROLLED BACK: staging runs <it> again; exit 3
bash infra/deploy.sh --env staging --ref rehearsal/once-step --rehearse-rollback
#   -> new one-time steps: rehearsal_step_v1; NOT rolled back; exit 5 (1b's advice, staging's commands)
bash infra/deploy.sh --env staging --ref <the commit staging runs> --rehearse-rollback
#   -> REFUSED: ... doesn't know: rehearsal_step_v1; exit 1 (nothing changed)
bash infra/deploy.sh --env staging --ref <the commit staging runs> --rehearse-rollback --no-auto-rollback --data-changed-ok
bash infra/restore.sh --env staging --from <the snapshot above>     # 1b's "go back", the order production uses
git push origin --delete rehearsal/add-column rehearsal/once-step  # from the PC
```

The column and the mark the rehearsal left are gone with the restore.

------

## 4. The retention clean-up (`RETENTION_CLEANUP`)

The retention clean-up (`apps/bot-service/app/reports/retention.py`; in
releases since v2026.11.30.1, switched `on` in production with
v2026.12.02.6) deletes signed-off cases, public reporters' details and old
history after their periods, and turns an account disabled for a year into
"Deleted user #<id>". **Neither can be undone** except by a restore, so a
rollback, a restore or a change of the switch needs the steps below. The
switch is `RETENTION_CLEANUP` (`off`, `dry_run` or `on`) in the stack's
`infra/.env`, applied with `compose.sh prod up -d` (README, "Switch the
flags"); Settings > Company > Data retention shows the last run.

### Rolling back past it (to a release before v2026.11.30.1)

Every release tag kept since the December history clean-up has the
clean-up, so this only happens when an older commit is deployed by hand.
The older code ignores the columns the clean-up uses (`users.disabled_at`,
`users.anonymised_at`); they stay in the database.

**While rolled back: leave every "Deleted user #<id>" account alone**
(review retention L7). The older code has no guard: an admin could enable
one, and give it a password with reset-password (it signs in as
`deleted-<id>`). No personal data comes back, but the account works again,
and after the roll forward it stays working: the current code refuses
every change to an anonymised account, a disable included. If it happened,
disable it on the Users page **before** rolling forward, or after it:

```bash
docker exec -i carlink_api python - <<'EOF'
from sqlalchemy import text
from app.reports.db import engine
with engine.begin() as conn:
    n = conn.execute(text("UPDATE users SET active = 0 WHERE anonymised_at IS NOT NULL AND active = 1")).rowcount
print(f"anonymised accounts disabled again: {n}")
EOF
```

(Signing in and every open session check `active`, so this ends them too.)

**Right before rolling forward: clear every disable date** (review
retention L2). The older code enables and disables accounts without
touching `disabled_at`, so an account enabled and disabled again meanwhile
keeps its *first* disable date, and the clean-up would count its year from
there and anonymise it early -- which can't be undone. The current code
catches the usual cases by itself (at start-up an active account loses its
date; an enable or disable in the history after the date restarts the
year), but not every one: the history is matched by the account's email
now, so an address changed after the re-disable slips through. Clearing
the column first is always safe: at start-up the release dates each
disabled account from its last change (`updated_at`), never earlier than
its real disable -- at worst its year starts a little later. On the older
release, as the last step before the deploy:

```bash
docker exec -i carlink_api python - <<'EOF'
from sqlalchemy import text
from app.reports.db import engine
with engine.begin() as conn:
    n = conn.execute(text("UPDATE users SET disabled_at = NULL WHERE disabled_at IS NOT NULL")).rowcount
print(f"disable dates cleared: {n}")
EOF
```

After the roll forward, run the anonymised-accounts command above once
more: it should print `0`.

### Switching it from `on` to `dry_run` or `off` (review retention-fixes N-L5)

A download or PDF render that overlaps a case's deletion can write a
little of that case back (a file in its month folder, an "exported" history
entry). The leftover sweep removes that: it looks at the cases the
clean-up deleted in the last 7 days that have no case row now (only those:
a restored case or one being made is never touched). **It runs only on an
`on` run.** So after switching `on` to `dry_run` or `off`, such leftovers
stay on disk until `on` comes back -- and if that is more than 7 days after
the last `on` run, they stay for good. It is rare (it needs that overlap),
but to leave nothing behind, run the sweep once by hand, any time from the
day after the last `on` run (when anything overlapping it has finished)
until 6 days after it:

```bash
docker exec -i carlink_api python - <<'EOF'
from datetime import datetime, timezone
from app.reports.retention import naive_utc, sweep_leftovers
left = sweep_leftovers(naive_utc(datetime.now(timezone.utc)))
print(f"leftover sweep done; folders it couldn't remove: {left}")
EOF
```

`0` is the normal answer. Above it, that many folders couldn't be removed:
each is logged on the screen by its kind of failure only (no case data);
run it again later in the same window. Switching back to `on` later needs
nothing: its next run sweeps the last 7 days again as usual.

### Restoring a copy made before an `on` run

The backups hold the database only. A copy from before an `on` run brings
back the rows that run deleted or anonymised (not the photos and PDFs it
removed: those cases open with their files missing). They are still past
their periods, so with `on` a later run deletes or anonymises them again,
a capped number per run. Tell the owner that the restore brought back,
until then, personal data the clean-up had already removed.

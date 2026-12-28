# infra

One VM (project `modular-bot-477206-a9`, Debian, user `weika`, shared with
the Solv and Xero apps) runs two Carlink stacks, each from its own clone:

| Stack | Clone | Compose project | Containers | Port | Address |
|---|---|---|---|---|---|
| production | `/opt/carlink-system` | `infra` | `carlink_api`, `carlink_dashboard`, `carlink_nginx`, `carlink_telegram_bot`, `carlink_parts_worker` | 127.0.0.1:8080 | https://carlink.34-16-92-98.sslip.io |
| staging | `/opt/carlink-staging` | `carlink-staging` | `carlink_staging_api`, `_dashboard`, `_nginx` (+ `_telegram_bot`, `_parts_worker` only on request) | 127.0.0.1:8081 | https://carlink-staging.34-16-92-98.sslip.io (the app's sign-in; signups off; noindex) |

| File | What |
|---|---|
| `docker-compose.prod.yml` | the stack (production as it is; staging adds the overrides below) |
| `docker-compose.staging.yml` | staging's differences: project, names, caps, profiles, AI lane |
| `docker-compose.ai-shared.yml` | the shared AI quota folder (one Gemini key for both stacks) |
| `staging.env.example` | the template of staging's `infra/.env` (names only) |
| `deploy.sh` | the deploy of either stack (`--env prod\|staging --ref <commit>`) |
| `compose.sh` | by-hand `docker compose` for one stack, with the right project and files |
| `migration_check.sh` | a release's database set-up on a throwaway copy (sandbox) |
| `backup.sh` | production backup: local copy (nightly / weekly / pre-deploy pools), optional offsite copy |
| `restore.sh` | the real restore of a copy into a stack (`--env staging\|prod`), and staging's `--snapshot` |
| `restore_test.sh` | test restore of a backup into a throwaway volume (changes nothing) |
| `pc-backup/` | the owner's PC copy: production's newest nightly copy and the case photos/PDFs, daily, to the owner's PC (its README) |
| `RUNBOOK-rollback-restore.md` | plain steps: roll back a deploy, restore a backup, what to check, the staging drill |
| `nginx.conf` | the nginx inside each stack |
| `host-nginx/` | copies of the host nginx sites (`carlink-app.conf`, `carlink-staging.conf`) |
| `tests/` | offline checks (CI): production's compose render, `deploy.sh`, the migration check, `backup.sh` retention and `restore.sh`, the PC copy |

------

## Releases: DEVELOP -> SANDBOX -> STAGING -> PRODUCTION

The owner's order for every system (22 Nov 2026):

```
 DEVELOP     a branch from master, a pull request ("how to test" + the flags list)
    |
    v
 SANDBOX     each change on its own, safely, BEFORE staging. May break; no real
    |        customer data except the throwaway copy in the migration check.
    |          A  smoke of the build: CI green (backend tests, dashboard tsc +
    |             build, guard, infra checks) -- the build in a throwaway context
    |          B  accuracy, only when AI / detection is touched: offline replays
    |             (0 calls), then benchmark runs on a SCRATCH database
    |             (run_bench.sh; they may run inside the staging api container,
    |             never on staging's own data), gate.py
    |          M  migration check: the release's init_db on a copy of production's
    |             database (migration_check.sh --ref <commit>)
    |        all pass -> stage it
    v
 STAGING     the production-like dress rehearsal of the FINISHED release: the
    |        same compose file and images, production's flags (infra/.env)
    |          S  smoke on staging (deploy.sh does it)
    |          C  the owner's acceptance trial (checklist below)
    |          D  the flags list for production (deploy.sh prints the difference)
    |        -> the owner's written "go"
    v
 PRODUCTION  the exact staged files: merge, then deploy.sh --env prod --ref <merge
             commit> (refused unless its files are the staged ones), backup
             first, smoke; flags switched on in production last
```

New AI behaviour ships switched off, is switched on in staging first, then in
production. **Fast lane** (a small urgent fix with no AI or detection
change): CI green + a staging smoke, the owner's OK in chat, then
`--fast-lane "<why>"` if the tree check can't pass.

### Sandbox gate (before staging)

| # | Check | How | Pass when |
|---|---|---|---|
| A | Smoke of the build | the pull request's CI run | `guard`, `backend` (with the infra checks), `dashboard` green |
| B1 | Offline replays (AI PRs) | `BENCH_SCRIPT=replay_links bash run_bench.sh ...` (0 calls) | `gate.py` PASS |
| B2 | Benchmark on a scratch DB (PRs that change what the AI finds) | `BENCH_CONTAINER=carlink_staging_api BENCH_REPO=/opt/carlink-staging bash apps/bot-service/scripts/bench/run_bench.sh <label> <commit> --repeat 3` -- staging lane of the shared key, best in the hours before the reset (12:00-15:45 Malaysia time) | `gate.py` PASS against the baseline |
| M | Migration check | `git -C /opt/carlink-staging fetch origin` (as weika), then `sudo bash /opt/carlink-staging/infra/migration_check.sh --ref <commit>` | PASS; any one-time data step named in the PR (rollback then needs a restore) |

The benchmark inputs (`cases/`, `key.json`, `reports/`) are copied into the
staging api container's `/tmp/bench` (0700) from `~/carlink-bench`, as for
production before (`run_bench.sh` prints the commands when they are
missing, a `chown -R 10002:10002` last: `docker cp` makes the copies root's,
and the api may run as the carlink user; a container recreate empties
`/tmp`). Its runs count in staging's
share of the key: 2 a minute, 300 a day (bench included), none while
production is busy (400+ that day).

### Staging (the dress rehearsal)

```bash
bash /opt/carlink-staging/infra/deploy.sh --env staging --ref <commit|branch>
```

Compose always runs with a clean environment: nothing exported in your
shell (a token, a port, a container prefix, a project) reaches either
stack; each takes its values from its own `infra/.env`. Never `export
TELEGRAM_BOT_TOKEN=...` for staging work -- it is ignored anyway, and the
rendered-config check refuses production's token in staging's `.env`.

It refuses before changing anything when: `infra/.env` lacks
`CARLINK_NAME=carlink_staging` / `NGINX_PORT=8081` / the key, or isn't 0600;
the clone is production's or has local edits; the shared AI folder is
missing or production doesn't mount it; or the RENDERED config (`docker
compose config`) isn't staging's -- project, container names, the one port,
volumes, the AI lane, staging's address, and no Telegram or worker token of
production's. It prints the flags that differ from production's (gate D),
checks out the commit (detached), checks the rendered config again, builds
(a failed build puts the old checkout back), starts, restarts nginx, closes
signups, runs the smoke checks and writes `/opt/carlink-staging/.deployed`
(what production's tree check reads).

| # | Staging checklist | Who | Pass when |
|---|---|---|---|
| S | Smoke on staging: health, 401s signed out, worker route and `/api/health/deep` 404 from outside, `/login`, containers running and not restarted since the deploy, every container healthcheck `healthy`, the in-container smoke (`python -m app.ops.smoke`: database quick_check and write lock, storage, signed-in `/api/auth/me`, `/api/reports` and `/reports` through nginx as the disabled smoke account, a PDF from a made-up report), logs clean since `up`, no token in a log, signups closed, https serves `/login` with a robots.txt that keeps search engines out, production still mounts the shared AI folder; then a second look 2 minutes later (restarts, health, logs) | `deploy.sh` (again any time: `--smoke-only`) | `smoke: PASS` and `second look: PASS` -- don't use staging (no trial) until the https address serves `/login` |
| C1 | Sign in; Settings pages open | owner | works |
| C2 | New case: upload photos (the seed's placeholders via `--images-out`, or a non-customer photo set), detection, edit parts, file, sign off | owner | works, nothing odd |
| C3 | PDF and Excel download | owner | open and look right |
| C4 | 3D map, case list | owner | loads |
| C5 | The pull request's own feature, from its "how to test" | owner | works as described |
| C6 | Telegram, only if the PR touches the bot: a separate TEST bot (its token in staging's `.env`: deploy.sh then runs and smoke-checks staging's bot; emptied, the next deploy removes it) | owner | works |
| D | The `.env` changes production needs (the PR's flags list; deploy.sh's "flags that differ") | lead -> owner | the owner has read them |

Then the owner writes **"go"**.

### Production

1. Bring the pull request up to date with `master` (so the merge has the
   staged files exactly), merge it -> commit M.
2. `bash /opt/carlink-staging/infra/deploy.sh --env prod --ref master` (any
   clone's `deploy.sh` works: it doesn't depend on where it sits). It refuses
   unless M's files are the ones staging last deployed with smoke PASS, backs
   up with the release's `backup.sh` (and checks the copy is fresh), checks
   out M (detached), builds, restarts nginx, runs the smoke checks on 8080,
   writes `/opt/carlink-system/.deployed` and a line in
   `~/carlink-deploy.log`.
3. Switch the flags on in production's `infra/.env` last, then
   `bash /opt/carlink-staging/infra/compose.sh prod up -d` -- it checks the
   rendered config, recreates what changed AND restarts `carlink_nginx`
   afterwards (recreated containers get new addresses; without the restart
   nginx answers 502, as on 2026-10-20) -- and smoke again
   (`deploy.sh --env prod --smoke-only`). Never a bare `docker compose` for
   this.

Run production deploys inside `tmux` (a dropped SSH connection mustn't stop
one half-way, a rollback included).

Exit codes: 0 = deployed, smoke PASS. 2 = deployed, but a smoke check
failed (staging; production with `--no-auto-rollback`, or with no release
recorded as passing to go back to), or production passed every hard check
with WARNINGS: log lines or the smoke account's name (look at the output,
then `--smoke-only` again or roll back), or warnings that are never the
release's and never a reason to go back -- the certificate (under 21 days
left or ended, not for the stack's name, unreadable) or no active certbot
timer, and the nightly backup (its newest copy over 26 hours old, dated in
the future, or none): tell the owner (`RUNBOOK-rollback-restore.md`, "Other
WARN lines"). The disk `WARNING` from 70% (the shared Docker build cache is
not pruned) is printed only; it doesn't change the exit code.
**Production rolls back by itself** when a
hard check fails (containers down or restarted, unhealthy, the in-container
smoke, the HTTP checks; `up`; `nginx -t`) -- never for log lines alone -- to
the last release that passed: its images are readied, the new api and bot
stopped (whatever their state, and checked to be stopped), the database
compared with just before the start, then (same, or only additions: new
tables, columns, plain indexes, views -- listed loudly) its commit checked
out and started, the smoke run again, both recorded -- exit 3 = back on the
old release and it passes; exit 4 = the rollback failed too, act now.
**Exit 5** = it failed, but the release had changed the data (a new one-time
step `upgrade:*`; anything dropped or changed in the schema; a new UNIQUE
index or trigger on a table that was there; a table rebuilt), or that can't
be told (a container that won't stop, marks that can't be read): NOT rolled
back, what was running runs again, a person decides
(`RUNBOOK-rollback-restore.md` 1b). Wherever it doesn't roll back by itself
(exit 2, 4) it prints a `data:` line, and 1b's advice instead of a rollback
command when the data changed. Every production start keeps the data's
fingerprint from just before it (`<clone>/.data-before-<commit>.json`, the
last 3). A deploy of any other release compares with its own (when it ran
before) or the running release's, and refuses when the data changed in a
way that release doesn't know: its code doesn't name the one-time step,
UNIQUE index or trigger (a release from before it, or a revert); 1b's "go
back" adds `--data-changed-ok`. Going back, it first stops the running api
and bot and checks again. `restore.sh` removes these fingerprints. The
database is never restored by a rollback. Data changes must go through
`_once` steps (`reports/db.py`): a fix that rewrites rows with no mark isn't
seen. **Rehearse all of this on staging** with `--rehearse-rollback`
(`RUNBOOK-rollback-restore.md` section 3): staging then does the same, on
its own volume and containers only.

**Images per release:** every built image is tagged with its commit
(`carlink-api:<first 12 of the commit>`, staging's `carlink_staging-api:...`;
`CARLINK_RELEASE`, set by `deploy.sh` and `compose.sh` only). The last 3
releases of each stack are kept; a deploy of a kept commit (a rollback, a
redeploy) starts its images with no build (`--rebuild` builds anyway). A
commit from before 26 Nov 2026 has no tags and always builds. `.deployed` and
the deploy log record `release=`, `build=built|reused` and the image ids.
Nothing is pruned host-wide (Solv and Xero share this Docker): a deploy
removes, by id, only images that had the stack's own names when it started
(production `carlink-*`; staging `carlink_staging-*`, `carlink-staging-*`)
and are left with no tag. Untagged ones it can't tell are Carlink's stay: an
`infra-*` image with no `carlink-*` name (any app's project may be called
infra), and those left by a run that died after a build or retag, an
auto-rollback's retag, or a by-hand `compose.sh ... build`.
The api and the bot also get `CARLINK_RELEASE` in their environment, so
every AI run's stamp names its release beside its detection profile (C1,
`app/ai/profile.py`). The record's `profile=` is read in the running api
after a start that went up: `unknown` otherwise, and never the id of a
release that was rolled back.

### Roll back

- **Code** (about a minute with its kept images, else a rebuild of about
  5): `bash infra/deploy.sh --env prod --ref <previous> --fast-lane "rollback"`
  (`previous=` in `/opt/carlink-system/.deployed`, or the deploy log). The
  database keeps any new columns; older code ignores them. It refuses when
  the running release changed the data since it started (then 1b of the
  runbook). Step by step, with what to check after:
  `RUNBOOK-rollback-restore.md`.
- **Before rolling back past the release that seals company AI keys**
  (PR #70, `app/ai/company_seal.py`): an older release reads a sealed row as
  if it were the key and Google refuses it, so every company key added in
  Settings since that release (sealed whatever `SEAL_COMPANY_KEYS` says), or
  sealed by the switch, stops working. First, in this order:
  1. set `SEAL_COMPANY_KEYS=off` in `infra/.env` and recreate the api so it
     takes effect (`bash infra/compose.sh prod up -d api`; a plain
     `docker restart` keeps the old value) -- with it `on`, any api restart
     after step 2 seals the rows again;
  2. `docker exec carlink_api python -m app.ai.company_seal unseal` (a dry
     run: counts only), then `... unseal --confirm`, then `... status`
     (`0 sealed`);
  3. add no company key in Settings > Company until the rollback is done:
     a key added now is sealed again;
  4. then roll the code back as above. The keys are plain in the database
     (and its backups) again, as before that release.
- **After rolling forward again** past a rollback to before step 2B (part
  observations): older code does not drop a case's observations when it is
  reopened or deleted, so run
  `docker exec carlink_api python scripts/backfill_part_observations.py --apply`
  once (a dry run first without `--apply`; counts only).
- **Data**: only when data is damaged or a one-time data step must be undone
  -- restore the pre-deploy backup with `restore.sh` ("Backups" below).
  Everything written since is lost: the owner's call.
- **Staging**: `deploy.sh --env staging --ref <anything>`; to reset its data,
  `bash infra/compose.sh staging down -v` (staging's volumes only:
  `carlink-staging_*`), deploy again, seed again.

### Every day

```bash
bash /opt/carlink-staging/infra/compose.sh staging ps
bash /opt/carlink-staging/infra/compose.sh staging logs --tail 50 api
bash /opt/carlink-staging/infra/compose.sh staging stop      # stays stopped, even after a reboot
bash /opt/carlink-staging/infra/compose.sh staging up -d     # again, same commit (nginx restarted after)
bash /opt/carlink-staging/infra/deploy.sh --env staging --smoke-only
docker exec carlink_staging_api python scripts/seed_staging.py   # missing seed data back
docker exec carlink_staging_api cat /tmp/seed-staging-passwords.txt   # new seed passwords (then rm it)
bash /opt/carlink-staging/infra/compose.sh prod ps | logs ... # production: read-only verbs, up/restart/start, exec
```

Never a bare `docker compose -f infra/docker-compose.prod.yml ...`: in the
staging clone, without `-p` and the staging override, that is production's
project; in production's, without `docker-compose.ai-shared.yml`, production
silently drops the shared AI folder (staging's smoke then fails). And a bare
`up` never restarts nginx. `compose.sh` (and `deploy.sh`) always pass the
right project and files, in a clean environment. For production
`compose.sh` takes only ps logs config top images port events exec stats up
restart start version ls -- never down / rm / kill / stop / volume / build,
nor -v / --volumes / -V / --build (`down -v` would delete the live data).

**Whose scripts run where (one-owner repo, accepted):** `deploy.sh
--fast-lane` runs the release's own `backup.sh` as root with no staging run
behind it, and `compose.sh prod` from the staging clone is the staged
pull request's copy of `deploy.sh` acting on production. Both are fine while
only the owner and the lead push to this repo; run production's commands
from a clone at a reviewed commit when in doubt.

### The shared AI quota (one Gemini key, owner decision 22 Nov)

Google's free limits are per Google Cloud project: one daily allowance per
model (~500 a day on each light model) and one per-minute window for both
stacks. Both stacks keep their AI window, today's request counts (per model,
per lane) and the "day used up" memory in one host folder,
`/opt/carlink-ai-shared` (root, 0700 when made; root with the group
`carlink` (10002), 2770, once a stack runs as the carlink user -- "Non-root
api and bot" below), mounted at `/app/ai-shared`
(`docker-compose.ai-shared.yml`; `app/ai/quota_guard.py`):

| Lane | Rule |
|---|---|
| production | up to 12 requests a minute of its own (`GEMINI_QUOTA_PROD_PER_MINUTE`), 4 s apart; never waits for staging; its base pipeline is never cut |
| staging (app and benchmark) | a request only while the minute's window, with it, holds at most 6 and at most 2 of staging's own (the 14-a-minute budget for both stacks minus production's 12, so the two never pass 14 in any minute); nothing more until the reset (midnight Pacific = 16:00 Malaysia time, 15:00 in US summer) once staging has sent 300 that day, production 400, or a model has fewer than 300 left; never a model with no known daily limit (the strong model's 20 stay production's) |

Every request sent is counted, busy (503) answers and retries included.
Production's extras tier for later features (`quota_guard.extras_tier()`):
RICH above 50% of the 3.5-lite day left, NORMAL 25-50%, LEAN below.

The folder is written by both stacks, and staging runs code under test as
root, so production treats it as untrusted: no lock there is waited for more
than 2 s (then production uses its own window, staging is refused, the day
memory reads "nothing remembered"); no symlink is followed (a planted one is
refused or replaced, never written through); temp files have random names.
The files are versioned (`v1-<key tag>.json`): **a pull request that changes
`quota_guard.py` or `allowance.py`'s files must use new names** (`v2-...`),
or while it is staged the two stacks would rewrite each other's history.

Once the folder exists, production behaves a little differently (accepted):
a busy (503) or per-minute-429 retry takes a slot like any request, so it
counts toward the 12 a minute and waits for the 4 s spacing; each process
merges its own "day used up" memory into the shared one on first use. The
guard pools requests per API key, while Google pools them per Google Cloud
project: two company keys in one project are not counted together (today
there is one).

Today's counts: Settings needs no change -- an admin's `GET /api/system/info`
has `ai_quota` (per key by label, per model per lane, what's left, whether
staging has stopped, the tier). From the server:
`docker exec carlink_staging_api python -c "import json; from app.ai import quota_guard; print(json.dumps(quota_guard.summary(), indent=1))"`.

Without the folder (or before it is mounted) production keeps its own
per-volume files exactly as before, and staging sends nothing. The limits
are settings (`GEMINI_STAGING_*`, `GEMINI_QUOTA_DAY_LIMITS`; defaults in
`app/config.py`), changed in a stack's `infra/.env`.

### Non-root api and bot (S-M7, QA-G13-10)

The api and the Telegram bot (one image, `apps/bot-service`) can run as the
image's own user `carlink`, **fixed at 10002:10002 in both stacks**, instead
of root: `CARLINK_RUN_AS=carlink` in a stack's `infra/.env` (compose's
`user: ${CARLINK_RUN_AS:-root}`; unset or `root` = as before; anything else
is refused). The dashboard (`node`) and the parts worker (`parts`, 10001)
already run as their own users; nginx is the stock image.

Their data was written by root, so before the api and bot start as carlink,
`deploy.sh` (a deploy, an automatic rollback, `compose.sh ... up`) runs, as
root, in a one-off container of the api with the api's own mounts:

    docker compose ... run --rm --no-deps -T --user root api python -m app.ops.storage_owner

- `bot_data` (`/app/storage`: the database and its -wal/-shm, `incidents/`,
  `intake/`, `ai_derived/`, `tmp/`, `.last_backup`) and `ai_secrets`
  (`/app/secrets`): everything owned by 10002:10002. Modes stay as they are.
- the shared AI folder (when mounted): the group 10002 on everything,
  folders 2770 (setgid: what is made inside keeps the group), files 0660;
  owners stay. This release's code makes its new files there the same way,
  so a stack still running as root and one running as carlink both read and
  write them. Only a folder laid out as the quota folder is touched: only
  `day/ window/ locks/ allowance/` at its top, only their quota files in
  them (`v1-<tag>.json|.lock`, `days.json|.lock`, `.<name>.<x>.tmp`), no
  exec bit, nothing deeper, no symlink. Anything else (a wrong
  `CARLINK_AI_SHARED_DIR`, e.g. `/opt`) is **LEFT ALONE**, nothing changed
  or named there; the step then exits 3 and `deploy.sh` warns but still
  starts as carlink (what's in a folder both stacks write must not decide
  who a stack runs as). In production `deploy.sh` also refuses any
  `CARLINK_AI_SHARED_DIR` other than `/opt/carlink-ai-shared` (it takes it
  from the shell that runs it, never from `infra/.env`: unset it there).
- the code (`apps/bot-service/app` of the checkout, mounted read-only): only
  looked at -- every file and folder must be readable by all, as git makes
  them with umask 022 or 002 (a checkout made with umask 077 fails the
  step; `chmod -R a+rX <checkout>/apps/bot-service/app` fixes it). The
  image's own copy is made readable by all when it is built.
- Only owners and modes change -- never a file's contents; no symlink is
  followed; another filesystem inside a volume is left alone. Only what
  isn't right yet changes: the first run walks the volume (seconds to a
  minute), the next ones change nothing. It runs while the old containers
  still serve, then once more after the up (what a root container wrote
  while it was being replaced). If it fails, the api and bot start **as
  root, as before**, and the smoke says so (production WARN, staging FAIL).
  `compose.sh ... up` does the same (it never refuses an up for it), and
  skips the step for an up of only nginx, the dashboard or the parts worker.
- The smoke checks who each container runs as, and (in the api) that it can
  read and write all of its volumes (a FAIL if not) and the shared folder
  (only a WARN, exit 4: production WARN with no rollback, staging FAIL --
  another stack's files must never roll a good release back; a write in
  progress, `.<name>.<x>.tmp`, and an entry gone meanwhile never count).
- By hand: `docker exec carlink_api python -m app.ops.storage_owner --check`
  counts what isn't the carlink user's (changes nothing).

The host still reads everything as root: `backup.sh`, the PC copy
(`pc-backup/server_part.sh`, `sudo -n`), `deploy.sh`'s data check and
`restore.sh` (which keeps the live file's owner) need nothing new. SQLite run
as root gives a new -wal/-shm the database file's owner by itself.
`migration_check.sh` and `restore_test.sh` run their throwaway containers
`--user 0:0`. `docker exec` runs as carlink by default once switched (so it
makes no root files); `docker exec -u 0` would -- the next start's step, or
the command above as root, fixes them.

**Order (both stacks write the shared folder, by number):**

1. Deploy this release to staging, then production, with the switch OFF
   (root, as before). Both now write the shared folder group-shared.
2. Staging: `CARLINK_RUN_AS=carlink` in `/opt/carlink-staging/infra/.env`,
   deploy again; its staging check.
3. Production: the same, through the release flow.

Never switch a stack to carlink while the OTHER stack runs a release from
before this one: that code writes the shared files 0600 for root, which the
carlink user can't read -- this release never writes over such a file
(production then uses its own window for that request, staging is refused),
but the two would stop counting together. What `deploy.sh` and `compose.sh`
check (a release "from before this one" = no `app/ops/storage_owner.py`):

- **A stack about to start as carlink** (a deploy, an automatic rollback,
  `compose.sh ... up`) first looks at the code the OTHER stack's api
  container mounts. From before this one (or no code mount to look at): the
  step is skipped and this stack starts **as root**, as before (production
  WARN, staging FAIL) -- its switch waits until the other stack runs this
  release.
- **Staging, while production runs as carlink:** a deploy of such a
  release, a rehearsed rollback to one, a deploy whose automatic rollback
  would go back to one, and `compose.sh staging up` of such a checkout are
  refused.
- **Production, while staging runs as carlink:** the same is only a warning
  (a production deploy or rollback is never blocked): staging's AI then
  waits until production is forward again or staging is back to root.
- **Not covered:** anything started without these scripts (a plain
  `docker compose up`, `docker start` of an old container), a stack
  whose api container doesn't exist at that moment (taken as not writing
  the folder), and a clone checked out by hand without a restart (the
  other stack is judged by the code on disk in its clone, not by what its
  running containers loaded).

| Production \ staging | root, old release | root, this release | carlink, this release |
|---|---|---|---|
| root, old release | as before | as before | staging's AI refused, production unaffected (reached by a production rollback: warned) |
| root, this release | as before | as before | both count together |
| carlink, this release | not through these scripts (production's switch waits as root; staging's old release refused) | both count together | both count together |

**Rolling back** to a release from before this one: nothing to do for the
data (root reads and writes the carlink user's files; the step is skipped
for a release without the switch). Rolling forward again: the step runs at
the start and fixes whatever root wrote meanwhile -- **only with a
`deploy.sh` from this release or newer**. An older one (e.g. the staging
checkout still at the old release after a rollback) checks out the new
compose file, so the api and bot start as carlink with **no step**. The
smoke does not always catch it: files root wrote meanwhile that the app can
still replace count as usable, and only root-owned folders make it fail
(staging, 29 Dec 2026: 2 root files left, smoke PASS). So after a roll
forward from an old checkout, run the same deploy **once more**: the
checkout now holds the new `deploy.sh`, and its step fixes what root wrote.
Then `sudo find <volume> ! -user 10002 | wc -l` must print 0. Or set
`CARLINK_RUN_AS=root` first. To go back to root without a code rollback:
`CARLINK_RUN_AS=root` and `compose.sh ... up -d`.

### First setup of staging (once; the lead, the owner for sudo)

See `plans/2026-11-22-enhance-staging/D2-report.md` "Server steps" for the
annotated order. In short:

1. `ss -ltn | grep -E ':8081\b'` is empty; `free -g`, `df -h /` show room (~5 GB RAM, ~10 GB disk).
2. **sudo**: `[ -d /opt/carlink-ai-shared ] || sudo install -d -m 700 -o root -g root /opt/carlink-ai-shared`
   (only when it isn't there: `install -d` on the folder resets it to 0700,
   and once a stack runs as carlink it is `root:10002 2770`, which that
   would take away from it -- never re-run it on an existing folder);
   `sudo install -d -o weika -g weika /opt/carlink-staging`.
3. `git clone https://github.com/WeiKangTen123/carlink-system.git /opt/carlink-staging`.
4. `install -m 600 infra/staging.env.example infra/.env`; the Gemini key from
   the running production container through a pipe (never on screen or in a
   command line); production's flag lines appended (the example file has the
   `grep`).
5. **sudo**: the host nginx site `host-nginx/carlink-staging.conf` (no
   basic auth since 23 Nov: the owner chose one sign-in page), `certbot --nginx -d carlink-staging.34-16-92-98.sslip.io`.
   A site that fails `nginx -t` and stays in `sites-enabled` breaks the next
   reload (a certbot renewal) or reboot for **Solv and Xero too**, so every
   `nginx -t` has its undo:
   `sudo nginx -t || sudo rm /etc/nginx/sites-enabled/carlink-staging` --
   after linking the site, and again after certbot. Don't use staging until
   `https://carlink-staging.34-16-92-98.sslip.io/login` answers 200 over
   https (until then a password would go over plain http).
6. `bash infra/deploy.sh --env staging --ref <commit>` (the very first time,
   before production runs the guard: `--allow-unshared-prod`), then
   `docker exec carlink_staging_api python scripts/seed_staging.py`.
7. Production joins the shared folder with its next deploy (the folder
   exists, so `deploy.sh` adds the override); from then on staging deploys
   check that production mounts it.

------

## Pinned images and locked packages

What a build installs is fixed in git (owner's rule: versions locked with
hashes, base images pinned), so the images production builds from a commit
hold the same packages as the ones staging tested from it.
`infra/tests/test_build_pins.py` (CI) keeps it that way.

| What | Where | Pinned by |
|---|---|---|
| api + bot Python packages | `apps/bot-service/requirements.txt`, the lock made from `requirements.in` | exact versions + sha256, `pip install --require-hashes` (image and CI) |
| parts-worker Python packages | `tools/parts_mcp/requirements-worker.txt`, from `requirements-worker.in` | the same |
| base images | the `FROM` lines of the three Dockerfiles | `tag@sha256:digest` |
| nginx | `docker-compose.prod.yml` `image:` | `tag@sha256:digest` |
| dashboard npm packages | `apps/dashboard/package-lock.json` | `npm ci` (integrity hashes) |

Not pinned: the Debian/Alpine packages the Dockerfiles install
(`apt-get install`, `playwright install --with-deps`) take the distribution's
current security updates at build time. Chromium itself is the one the
pinned `playwright` version names.

**A lock**: change the `.in` file, then re-make the lock with the `uv pip
compile ... --generate-hashes` command written at the top of that `.in`
(Linux, the image's Python), and commit both. Dependabot's pip PRs re-make
`apps/bot-service/requirements.txt` the same way.

**A digest**: Dependabot's `docker` / `docker-compose` PRs refresh them
weekly. By hand, take the tag's current digest and paste it after the `@`
(the dashboard has the same image on two `FROM` lines):

```bash
docker buildx imagetools inspect python:3.13-slim        # the "Digest:" line
# without Docker (any shell with curl and python3):
img=library/python tag=3.13-slim
tok=$(curl -s "https://auth.docker.io/token?service=registry.docker.io&scope=repository:$img:pull" \
      | python3 -c 'import sys, json; print(json.load(sys.stdin)["token"])')
curl -sI -H "Authorization: Bearer $tok" \
     -H "Accept: application/vnd.oci.image.index.v1+json" \
     -H "Accept: application/vnd.docker.distribution.manifest.list.v2+json" \
     "https://registry-1.docker.io/v2/$img/manifests/$tag" | grep -i docker-content-digest
```

CI builds no image: a base-image change is proved by its staging deploy
(which builds), like any Dependabot docker PR.

**Resource caps (production)**: api 4 GB / 2 CPUs, telegram-bot 2 GB / 1.5,
dashboard 1 GB / 1, nginx 128 MB / 0.5, parts-worker 512 MB (idle use is
about 100, 100, 60 and 5 MB; PDF rendering and photo processing need the
rest -- the api's worst case, two renders and four photo decodes at once,
is estimated at 2.5-3 GB, plus one big photo being made smaller (over 60 MP,
one at a time: up to ~1.8 GB for a 300 MP HEIC, a few hundred MB for a
200 MP phone JPEG, which is decoded at half size); measure it on staging,
whose api has the same 4 GB, and record the peak here). At its cap the kernel stops that
container only, never Solv, Xero or the other Carlink containers. Staging
keeps its own caps (`docker-compose.staging.yml`): its api has production's
4 GB (since 28 Dec 2026, QA-G4-11: at 1.5 GB a 150-photo staging test ran
out where production wouldn't, so it proved nothing) but 1 CPU, not 2;
dashboard and parts-worker 512 MB, nginx 64 MB, all at low CPU; its
telegram-bot has production's 2 GB, because Confirm & save renders the
report PDF with headless Chrome there and a 40-photo case went over 512 MB
(6 Dec 2026). About 7.1 GB if everything ran at once (6.6 GB without the
parts worker, which is off unless asked for). Caps are ceilings, not use:
both stacks idle at about 0.5 GB together, and 13 GB of the VM's 16 were
free on 23 Dec 2026. Both stacks at every cap at once would be 14.7 GB,
leaving only about 1 GB of the 16 for the system, Solv and Xero -- too
little, so the caps alone don't keep production safe (`test_compose.py`'s
15 GB line is a tripwire for raising a cap, not a promise of room). A heavy
staging test belongs at a quiet hour, watching `free -m`; if memory ever
ran out, staging's `oom_score_adj 500` has the kernel stop staging's
containers before production's, Solv's or Xero's.

**An init in api and telegram-bot** (`init: true`, both stacks; safety
review L4, 13 Dec 2026): Docker's small init runs as PID 1 and python under
it, so the Chromium helpers a PDF render leaves to PID 1 are reaped instead
of staying as zombies. To check after a deploy, render a PDF, then
`docker exec carlink_api sh -c 'grep -h "^State:.Z" /proc/[0-9]*/status | wc -l'`
(staging: `carlink_staging_api`) says 0.

------

## Backups (production only)

`backup.sh` makes a checked SQLite copy of the live database
(`/root/.carlink-backup/local/v2/<kind>/carlink-<kind>-<UTC time>.db`,
root-only). It runs every night from cron (`nightly`, the default) and
before every production deploy (`deploy.sh` passes `--kind predeploy`; it
stops if the backup fails). Each kind keeps its own pool, in its own folder,
so a busy release week no longer pushes the nightly copies out:

| Folder and name | Kept |
|---|---|
| `local/v2/nightly/carlink-nightly-<UTC>.db` | the newest 30 |
| `local/v2/weekly/carlink-weekly-<UTC>.db` | one per ISO week (a copy of its first nightly), 12 weeks |
| `local/v2/predeploy/carlink-predeploy-<UTC>.db` | the newest 20 |

The copy just made and the newest of each kind are never deleted, whatever
the clock says. The pools are in `v2/` because a `backup.sh` from before
26 Nov 2026 keeps only the newest 14 `local/carlink-*.db` and deletes the
rest: it never looks into a subfolder. The older `local/carlink-<UTC
time>.db` copies stay where they are (an older backup.sh still prunes those
to 14), `restore.sh`'s `local/v2/prerestore/` safety copies and anything
else are never touched. The nightly run waits up to 30 minutes while a
deploy or a restore holds the deploy lock. It refuses any volume other than
production's `infra_bot_data`, so a staging stack is never backed up and
never writes to the backup folder or bucket.

Today the copy is **local only**: no bucket is set, and the script says
`offsite copy skipped: BACKUP_BUCKET not set` and exits 0. Settings >
Company then shows the last backup with "uploaded: no". The case photos and
PDFs are not in the local copy; they are only mirrored when a bucket is set.

The second copy is on the owner's PC (owner's choice, 26 Dec 2026, instead of
a paid bucket): `pc-backup/pull_backup.sh`, run daily by a Windows task, pulls
the newest nightly copy (checked again on the PC) and every new photo and PDF
to `~/carlink-backups/` there. It only reads the server. See
[`pc-backup/README.md`](pc-backup/README.md).

The record of the last run is `.last_backup` in the data volume (`at`,
`reports`, `local_path`, `uploaded`, `bucket`); the api shows it in
Settings > Company (it never sends `local_path`). A `--kind predeploy` run
also writes the same to `.last_predeploy`, which `deploy.sh` reads (a
nightly copy made at the same moment can't take its place).

### Run it by hand

```bash
sudo bash /opt/carlink-system/infra/backup.sh
```

### Nightly cron line

The cron line runs `/usr/local/lib/carlink/backup.sh`: a root-owned copy
that `deploy.sh` installs after every production deploy that passes its
smoke, from the release now running (only a v2 one; going back to an older
release, or a release that fails, leaves it as it is). So the nightly copy
never depends on which commit production's clone has checked out. (This is
a path outside `/opt/carlink-*`: the owner's OK, with the crontab edit.)

In user `weika`'s crontab, which the **Solv and Xero apps share: change only
Carlink's line**, matched by its exact paths. 19:30 UTC is 03:30 in
Malaysia. Once, after the first production deploy of 26 Nov 2026's ops
changes (it installs the file), with the owner's OK:

```bash
# 0. the installed script, and sudo allows it without a password (the cron line uses sudo -n)
sudo ls -l /usr/local/lib/carlink/backup.sh
sudo -n -l | grep -E 'ALL|/usr/local/lib/carlink/backup.sh'   # an "(ALL) NOPASSWD: ALL" line, or this path
# 1. a safety copy, named to the second (a second run the same day can't overwrite it)
ts=$(date +%Y%m%d-%H%M%S); crontab -l > ~/crontab-before-carlink-backup-$ts.txt
# 2. exactly the lines that go (Carlink's, by their full paths -- nothing of Solv's or Xero's)
crontab -l | grep -nF -e '/opt/carlink-system/infra/backup.sh' -e '/usr/local/lib/carlink/backup.sh'
# 3. the edit: those lines out, the new one in
( crontab -l | grep -vF -e '/opt/carlink-system/infra/backup.sh' -e '/usr/local/lib/carlink/backup.sh'
  echo '30 19 * * * sudo -n bash /usr/local/lib/carlink/backup.sh >> "$HOME/carlink-backup.log" 2>&1'
) | crontab -
# 4. must show only Carlink's line changed (one "<" old line, one ">" new line)
diff ~/crontab-before-carlink-backup-$ts.txt <(crontab -l)
# 5. no second Carlink backup elsewhere (it would run twice): both must print nothing
sudo crontab -l 2>/dev/null | grep -F carlink
sudo grep -rlF carlink /etc/cron.d /etc/crontab 2>/dev/null
# 6. run the new line once by hand, then look for tonight's kind of copy
sudo -n bash /usr/local/lib/carlink/backup.sh && sudo ls -l /root/.carlink-backup/local/v2/nightly/
```

If step 4 shows anything else, put the copy back at once:
`crontab ~/crontab-before-carlink-backup-$ts.txt`.

The script needs root (it reads the Docker volume and writes under
`/root`), hence `sudo -n`; the log is in weika's home, which the cron job
can write. Check it the next morning: `tail ~/carlink-backup.log` (and
`sudo ls /root/.carlink-backup/local/v2/nightly/`).

### Settings

Environment first, then `/root/.carlink-backup/backup.env` (root-only,
`KEY=value` lines; `sudo` drops the caller's environment, so the file is
the usual place):

| Name | Default | Meaning |
|---|---|---|
| `BACKUP_BUCKET` | not set | bucket for the offsite copy; unset = local copy only |
| `BACKUP_KEEP_NIGHTLY` | `30` | nightly copies kept |
| `BACKUP_KEEP_WEEKLY` | `12` | weekly copies kept (one per ISO week) |
| `BACKUP_KEEP_PREDEPLOY` | `20` | pre-deploy copies kept |

(`BACKUP_KEEP_LOCAL`, the single pool of 14 before 26 Nov 2026, is no longer
read.)

Exit codes: 0 = local copy made and checked (and uploaded, when a bucket is
set); 1 = anything else (no local copy, a refused volume, a bucket set
without credentials, or a failed upload). Each error says which.

**`INTEGRITY CHECK FAILED` in `~/carlink-backup.log` (or a deploy's
backup step):** the new copy failed `PRAGMA integrity_check`, so the live
database is damaged (often an index; its rows are usually still readable).
That copy is kept in `local/v2/failed/` (the newest 3; retention, the restore
test and the deploy's nightly check never look there; `restore.sh` refuses
it), nothing is recorded, and every nightly and pre-deploy copy fails the
same way, so deploys stop, until the live database is repaired. Tell the
owner; the repair (e.g. a REINDEX on a copy, then a restore) is the owner's
call.

### Test restore (changes nothing)

```bash
sudo bash /opt/carlink-system/infra/restore_test.sh    # production's newest NIGHTLY copy (by the time in its name)
sudo bash /opt/carlink-system/infra/restore_test.sh /root/.carlink-backup/local/v2/predeploy/carlink-predeploy-<time>.db   # or a given copy
sudo bash /opt/carlink-staging/infra/restore_test.sh --env staging   # staging's newest snapshot (restore.sh --env staging --snapshot makes them)
```

It copies the backup into a new throwaway Docker volume (in a container with
no network), runs `PRAGMA integrity_check`, counts the rows of every table,
counts the live tables read-only, runs the app's `init_db()` on the copy in
a throwaway container (no network, no ports, the checkout's code), prints
restored vs live per table, and removes the volume. The throwaway containers
run as root whatever the image's user (they get only the throwaway volume and
read-only mounts). PASS = the copy is intact, it has Carlink's `reports`
table with at least half as many cases as live has now (`--min-reports N`
sets the minimum for an old copy; 0 = none), `init_db` works, and (for the
copy `.last_backup` names) the case count is what `backup.sh` recorded. An
empty file, a file that isn't a database or isn't Carlink's FAIL, each with
a `restore-test: FAIL` line and exit 1; so does anything else that stops
it. With no copy given, the newest copy must be under 48 hours old (by the
time in its name), or it FAILs: the nightly backup may have stopped. The
live counts must be readable unless `--min-reports` is given (during a
restore the live api may be down). Rows changed since the backup are
listed, not failed. `--env staging` (run it from staging's checkout) uses
staging's volume, api container and `/root/.carlink-backup/staging/`
snapshots; staging has no nightly copies. Do it once after setting up
backups, and again now and then (e.g. monthly).

### Real restore (the owner's call: everything written since the copy is lost)

```bash
bash /opt/carlink-staging/infra/restore.sh --env prod \
    --from /root/.carlink-backup/local/v2/predeploy/carlink-predeploy-<time>.db --yes-really
```

As user weika, inside tmux (it uses sudo for the root-only files). It
checks the copy first (integrity, Carlink's tables, and whose copy it is:
the stack the api marks in its database at every start, app_settings
`ops:stack`; nothing changes if it fails), takes the deploy lock, stops
`carlink_api` and `carlink_telegram_bot`, keeps a safety copy of the current
database (`local/v2/prerestore/carlink-prerestore-<time>.db`), writes the
copy in with SQLite's online backup (the WAL handled; a file too damaged for
that is replaced instead; a busy one stops it), checks the result, starts
the containers, restarts nginx and runs `deploy.sh --smoke-only`. It prints the undo (a
restore from the safety copy) and records the restore in
`~/carlink-deploy.log` and `/opt/carlink-system/.restored`. Staging: `--env
staging` (it refuses production's copies -- by the mark inside, the name or
the folder -- any copy it can't place outside its own folder, and any file
inside a Docker volume); `--env staging --snapshot` makes
a copy of staging's database in `/root/.carlink-backup/staging/` for the
drill. The steps and the checks after: `RUNBOOK-rollback-restore.md`.

From the bucket (when one is set):
`gcloud storage cp gs://<bucket>/db/carlink-nightly-<time>.db /tmp/` first. Own AI
keys, and company AI keys saved sealed, need `ai-keys.secret` from
`infra_ai_secrets` when moving servers (see the header of `backup.sh`).
Without it, Settings > Company marks each sealed company key "needs
re-entering": the AI skips it (GEMINI_API_KEY still works) until an admin
removes it and adds the key again.

### Offsite copies (later, only if the owner wants them)

Not set up: the owner chose local-only for now. Cloud Storage's Always Free
tier covers 5 GB-months of Standard storage in `us-central1` (plus 5,000
Class A and 50,000 Class B operations a month), which a database copy a
night (kept 30 days) and the photo mirror should fit for a while. Run with
the owner's OK only, from a PC signed in as the project's owner:

```bash
PROJECT=modular-bot-477206-a9
ACCOUNT=tenweikan@gmail.com
BUCKET=carlink-backups-$PROJECT
SA=carlink-backup@$PROJECT.iam.gserviceaccount.com

# 1. Private bucket in us-central1 (Always Free region); db/ copies deleted after 30 days.
gcloud storage buckets create gs://$BUCKET --project=$PROJECT --account=$ACCOUNT \
  --location=us-central1 --default-storage-class=STANDARD \
  --uniform-bucket-level-access --public-access-prevention
printf '{"rule":[{"action":{"type":"Delete"},"condition":{"age":30,"matchesPrefix":["db/"]}}]}' > lifecycle.json
gcloud storage buckets update gs://$BUCKET --lifecycle-file=lifecycle.json --account=$ACCOUNT

# 2. A service account that can only use this bucket.
gcloud iam service-accounts create carlink-backup --project=$PROJECT --account=$ACCOUNT \
  --display-name="Carlink backup writer"
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --account=$ACCOUNT \
  --member=serviceAccount:$SA --role=roles/storage.objectAdmin

# 3. Its HMAC key, straight into the server's root-only file (never printed).
gcloud storage hmac create $SA --project=$PROJECT --account=$ACCOUNT \
  --format='value(metadata.accessId,secret)' |
gcloud compute ssh instance-20261104-111232 --project=$PROJECT --zone=us-central1-c --account=$ACCOUNT \
  --command='read -r id secret; sudo install -d -m 700 /root/.carlink-backup;
    printf "RCLONE_CONFIG_GCS_ACCESS_KEY_ID=%s\nRCLONE_CONFIG_GCS_SECRET_ACCESS_KEY=%s\n" "$id" "$secret" |
    sudo tee /root/.carlink-backup/hmac.env >/dev/null; sudo chmod 600 /root/.carlink-backup/hmac.env'

# 4. Name the bucket on the server and run a backup (it ends "done ... gs://<bucket>").
gcloud compute ssh instance-20261104-111232 --project=$PROJECT --zone=us-central1-c --account=$ACCOUNT \
  --command="echo BACKUP_BUCKET=$BUCKET | sudo tee /root/.carlink-backup/backup.env >/dev/null &&
    sudo chmod 600 /root/.carlink-backup/backup.env && sudo bash /opt/carlink-system/infra/backup.sh"
gcloud storage ls gs://$BUCKET/db/ --account=$ACCOUNT
```

Then a test restore from the bucket copy: `gcloud storage cp` one
`db/carlink-<kind>-<time>.db` to the server's `/tmp` and run
`sudo bash infra/restore_test.sh /tmp/carlink-<kind>-<time>.db` (an older
copy, from before most of today's cases: add `--min-reports N`, 0 = no
minimum).

From then on a failed upload makes `backup.sh` exit 1, so deploys stop until
it is fixed (`deploy.sh --no-backup` overrides, loudly). To go back to
local-only, delete `backup.env` (the bucket keeps what it has).

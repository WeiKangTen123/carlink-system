<!--
Fill in every section; write "none" where nothing applies.
The process (DEVELOP -> SANDBOX -> STAGING -> PRODUCTION) is in CONTRIBUTING.md.
Never paste keys, tokens, passwords or real customer data (names, plates,
VINs, phones, photos, IDs) into a PR: this repository is public.
-->

## What and why

<!-- What changes for users, and why. Link the plan or issue. -->

## How to test (owner trial steps)

<!-- Numbered steps the owner can follow on staging, and what they should see. -->

1.

## Risk

- [ ] touches AI/detection (benchmark gate needed)
- [ ] DB schema/data step
- [ ] infra/deploy
- [ ] personal data

<!-- personal data = collects, stores, shows or sends names, plates, VINs, phones, photos or IDs, or sends them to a new service. -->

## One-time data step (irreversible?)

<!-- "none", or: what it changes, roughly how many rows, and whether it can be undone.
Data changes only through a `_once` step (reports/db.py), never a bare
_DATA_FIXES line or a new JSON shape with no mark: deploy.sh's rollback
check only sees the marks and the schema. A release with a data step, or a
schema change that drops or changes something, is never rolled back by
itself: if its production smoke fails, deploy.sh stops with exit 5 and a
person decides (infra/RUNBOOK-rollback-restore.md, 1b): fix forward, or roll
the code back and restore the pre-deploy copy. Only additions (new tables,
nullable columns, indexes) still roll back. -->

## Flags: names, staging value, production value

<!-- New AI or risky behaviour ships switched OFF in production. -->

| Flag | Staging | Production |
|---|---|---|
| none | | |

## Gate results

- [ ] CI green
- [ ] Sandbox (local tests, fakes):
- [ ] Staging smoke:
- [ ] AI gate: PASS / FAIL, run id: <!-- or "not needed" (no AI/detection change) -->
- [ ] Owner "go" (date):

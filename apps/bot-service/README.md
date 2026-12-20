# Carlink bot-service (Phase 0)

Telegram (and a WhatsApp/Twilio stub) bot: send a photo and a short
description, get back an AI-drafted, human-confirmed Security Incident
Report as a PDF. See `../../docs/proposal.md` for the full architecture and
roadmap this fits into.

## What's actually built here

- **Telegram channel** (`app/channels/telegram.py`) — runs in polling mode, no public URL needed.
- **WhatsApp channel stub** (`app/channels/whatsapp.py`) — a Twilio webhook handler with the same conversation logic. It can draft and confirm reports, but can't attach the generated PDF back over WhatsApp yet (Twilio needs a public URL to fetch media from — see the comment at the top of that file).
- **AI drafting** (`app/ai/extraction.py`) — one Gemini call (photos + free text in, a validated `SecurityIncidentDraft` out via structured outputs), falling back through `GEMINI_MODEL_CHAIN` (default: Gemini 3.5 Flash-Lite → Gemini 3.1 Flash-Lite → Antigravity) so hitting one free-tier model's RPM/TPM/RPD quota doesn't stop the bot.
- **PDF rendering** (`app/rendering/`) — Jinja2 template → Playwright (headless Chromium) → PDF.
- **Storage** — SQLite (`app/reports/`) for report records, local disk (`app/storage/files.py`) for photos/PDFs, laid out as `storage/incidents/{year}/{month}/{incident_id}/`.
- **Minimal REST API** (`app/api/main.py`) — `/health`, `/reports`, `/reports/{id}`, plus the WhatsApp webhook route. Seed of the Phase 1 dashboard API.

Deliberately **not** built yet (see `docs/proposal.md` section J for when): Postgres/Redis/S3 (SQLite + local disk are enough for Phase 0 volume), the Next.js dashboard, vehicle-claim fields, part-price lookup.

## Setup

Requires Python 3.13 (the api image's and CI's; `.python-version`).

```bash
cd apps/bot-service
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.in  # the ranges; Linux uses the hashed lock requirements.txt (--require-hashes)
playwright install chromium     # one-time, for PDF rendering
copy .env.example .env          # then fill in TELEGRAM_BOT_TOKEN and GEMINI_API_KEY
```

**Telegram bot token**: message [@BotFather](https://t.me/BotFather) on Telegram, `/newbot`, follow the prompts, paste the token into `.env`.

**Gemini API key**: from aistudio.google.com/apikey. If calls fail with an auth error, check the key hasn't expired — a key copied from an OAuth flow (starts with something other than `AIzaSy`) is typically short-lived; get a stable one from the link above instead.

**Model fallback chain**: `GEMINI_MODEL_CHAIN` in `.env` is a comma-separated list, tried in order until one succeeds. Each model draws from its own separate RPM/TPM/RPD quota, so this is what lets the bot keep working after any single model's free-tier quota is exhausted. Edit it to match whatever's actually available in your Google AI Studio account.

## Dashboard sign-in

Every API route needs a signed-in user (`app/auth/`), except `/health` and
`/auth/login`. There is no sign-up: create the first admin from the command
line, then add everyone else in the dashboard (Settings → Users).

```bash
python -m app.auth.manage create-user --email you@example.com --name "Your Name" --role admin
python -m app.auth.manage reset-password --email you@example.com   # locked out / forgot it
python -m app.auth.manage list-users
```

In production run these with `docker exec -it carlink_api ...`. Sessions end
after 12 idle hours or 7 days (`AUTH_SESSION_IDLE_HOURS`,
`AUTH_SESSION_MAX_DAYS`). The cookie is HTTPS-only; browsers accept that on
`http://localhost`, but set `AUTH_COOKIE_SECURE=false` to use plain HTTP from
another machine.

## Verify the rendering pipeline (no credentials needed)

```bash
python scripts/render_sample.py
```

Renders `storage/sample_report.pdf` from fixed sample data. If this works, Jinja2 + Playwright are wired up correctly.

## Run the bot

```bash
python -m app.main
```

Message your bot on Telegram: `/new`, send a photo, then describe what happened. It'll draft, show you the summary, and generate the PDF once you reply `confirm`.

## Run the API (dashboard seed + WhatsApp webhook)

```bash
uvicorn app.api.main:app --reload
```

`GET http://localhost:8000/reports` lists everything filed so far. The WhatsApp webhook is `POST /whatsapp/webhook` — point a Twilio WhatsApp Sandbox at a tunnel to this (e.g. `ngrok http 8000`) to test it.

## Known limits

Decided and documented, not changed (each would change what saved cases print):

- **A car map part's condition never reaches a kit line that stands for it** (c1, `prefill.sync_annex_a`). When a car map part (e.g. the Front Bumper Absorber) has no row of its own, the line from another part's kit ("Front bumper absorber" in the bumper's kit) stands for it, with that part's condition and Repair rule. So the order decides: a bumper on Replace with its absorber on Repair, filed together, charges the kit line at 90.00 less 20% = 72.00; the absorber priced on its own row first charges 0.00 (Repair is disallowed at 100%).
- **A parking sensor's end comes from the other parts listed** (c3, `ANNEX_SENSOR_END`, off until its staging trial passes). The AI names a sensor only "Parking Sensor". With the switch on, its Annex A row is worded "Front parking sensor" and priced from past front-sensor lines when every other listed part at an end is at the front (or, when they say both ends or none, when a person ticked a point of impact naming the front); "Reverse sensor" when they are at the rear; otherwise as before. Past sensor lines that name no end ("Parking sensor bracket") are offered for both ends; "Parking sensor (front)" and "Front bumper parking sensor" count as front. A sub-part never stands for the sensor itself: when the model's past lines for the case's end are sub-parts only (a rear kit's bracket on a front case), the sensor's own row comes from the make's lines, or is left unpriced, and the sub-part prints beside it. A row the sensor already has that is the sensor itself (a plain "Parking sensor", a person's "PDC sensor"; not a sub-part, nor work on it such as "Parking sensor calibration" or "Paint parking sensor") stands for it: no second sensor row is added. A kept plain "Parking sensor" on a front case whose model has a "Front parking sensor" line still gets that line beside it, as on master. When the case shows an end, a row the sensor already has that is worded for the other end (filed "Front parking sensor", then the bumper corrected to the Rear Bumper; or a person's "Reverse sensor" on a front case) is flagged for a person to Keep or Remove, like a row whose part is gone (its note: "sensor line for the other end of the car"; it prints until then), and the case's end's line is offered beside it. With no end to go on, a row the sensor already has keeps its own end. The damage item keeps the name "Parking Sensor". The reporter's front/rear tap in the Telegram chat is not used: it is never stored on the case. Off, or with no end to go on, every sensor prints as before.
- **The AI never answers "No" to "Reported to police"** (c9). It gives Yes or leaves it Not known; No is only ever a person's answer, chosen in the case wizard or the edit form, stored as `reported_to_police: false` plus `said_no: true`. An old case's unticked box reads as Not known, and code from before c9 (a rollback) reads a No as Not known, never as Yes. The accuracy counts take a person's No as no AI field filled.

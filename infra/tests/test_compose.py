#!/usr/bin/env python3
"""Production's compose comes out the same; the staging stack cannot touch it.

    python infra/tests/test_compose.py      (needs PyYAML)

1. PRODUCTION UNCHANGED. infra/docker-compose.prod.yml rendered with the
   production env defaults (compose_render.py: GEMINI_API_KEY and
   TELEGRAM_BOT_TOKEN set, every other variable at its default) is compared
   with prod-compose.render.json, the render of master's file (c91a2c8) taken
   before the staging work. Only the differences in EXPECTED_PROD_CHANGES may
   appear, each with its reason, plus the release's new switch lines
   (EXPECTED_PROD_NEW_ENV), each added at config.py's default, and the
   hardening (EXPECTED_PROD_HARDENING: caps, read-only code, pinned nginx),
   and the retired switches' lines taken out (EXPECTED_PROD_RETIRED_ENV).
   With PUBLIC_BASE_URL set (as a server's infra/.env may set it), only
   those added and removed switch lines and the hardening. A deliberate change to
   production's compose updates the snapshot (or this list) in the same pull
   request, so the reviewer sees exactly what production will get.
2. THE SHARED AI FOLDER OVERRIDE (docker-compose.ai-shared.yml) on top of
   production adds the folder and one variable to api and telegram-bot,
   and nothing else.
3. THE STAGING STACK (prod file + docker-compose.staging.yml +
   docker-compose.ai-shared.yml, staging.env.example) shares no project,
   container name, volume, network or host port with production; every
   service is capped and killed first; the bot and the parts worker are off
   unless asked; the AI runs in the staging lane; and it refuses to render
   at all without CARLINK_NAME.
4. OPS SAFETY (owner, 26 Nov 2026): each built service's image is named per
   stack and tagged per release (CARLINK_RELEASE, which deploy.sh and
   compose.sh set), so a rollback can start a kept image; api, telegram-bot,
   dashboard and nginx have a container healthcheck that runs a program the
   image has, with no shell and no compose variable in it. And (C1) api and
   telegram-bot get CARLINK_RELEASE in their environment, on both stacks,
   for the detection profile's stamp. These are the only other differences
   production's render may show (EXPECTED_OPS_CHANGES).
5. AN INIT AS PID 1 (safety review L4, 13 Dec 2026): api and telegram-bot,
   the two that print PDFs with headless Chromium, run with `init: true` on
   both stacks, so the Chromium helpers a render leaves behind are reaped,
   not kept as zombies; the other services are as before.
6. WHO RUNS (S-M7, QA-G13-10): api and telegram-bot run as
   ${CARLINK_RUN_AS:-root} -- root by default (as before; production's
   render gains only `user: root`), carlink when a stack's infra/.env says
   so, on both stacks, the staging override never changing it; every other
   service has no compose user, so its image's own runs it: the dashboard's
   node, the parts worker's parts (10001); the bot-service image's own user
   is carlink, 10002:10002 (app/ops/storage_owner.py's numbers). nginx is
   the stock image (its master root, its workers nginx): out of scope.

Offline, no Docker, no real .env: only the repo's files and placeholders.
"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import compose_render as cr  # noqa: E402

REPO = cr.REPO
FAILURES: list[str] = []
PASSED = [0]

# Every difference production's render may show against the c91a2c8 snapshot,
# and why. Nothing else may differ.
EXPECTED_PROD_CHANGES = {
    # The default was the deleted old server (34.45.253.162, gone 2026-11-04).
    # A server whose infra/.env sets PUBLIC_BASE_URL sees no change at all.
    "services.api.environment.PUBLIC_BASE_URL": "default moved to the live address",
    "services.telegram-bot.environment.PUBLIC_BASE_URL": "default moved to the live address",
}
LIVE_URL = "https://carlink.34-16-92-98.sslip.io"

# Ops safety (section 4): the release-tagged image names and the healthchecks.
OPS_IMAGES = {"api": "api", "telegram-bot": "telegram-bot", "dashboard": "dashboard", "parts-worker": "parts-worker"}
OPS_HEALTHCHECKED = ("api", "telegram-bot", "dashboard", "nginx")
# C1 (the detection profile): api and telegram-bot are told their release
# (CARLINK_RELEASE, the image tag's value), which every AI run's stamp keeps.
RELEASE_ENV_SERVICES = ("api", "telegram-bot")
EXPECTED_OPS_CHANGES = ({f"services.{s}.image" for s in OPS_IMAGES}
                        | {f"services.{s}.healthcheck" for s in OPS_HEALTHCHECKED}
                        | {f"services.{s}.environment.CARLINK_RELEASE" for s in RELEASE_ENV_SERVICES})

# Release 1 (int/release-1): the switches of PR #38 (detection fixes F1-F7,
# batching B2-B5/B9) and Wave 2 (E7, E9a, E11, E12) are passed through the
# shared x-bot-service block, so api and telegram-bot each get these lines,
# added at config.py's defaults = today's behaviour (test_enh_fixes,
# test_enh_batching and test_enh_wave2 section 0 check each default against
# config.py). They may appear only as ADDED, with exactly these values; a
# server's infra/.env that sets one gets its own value, as for any variable.
EXPECTED_PROD_NEW_ENV = {
    "INTAKE_MAIN_READ_FALLBACK": "off",
    "INTAKE_KEEP_CUT": "off",
    "INTAKE_KEEP_OTHER_SIDE": "off",
    "INTAKE_LINK_HIDDEN_NO": "keep",
    "INTAKE_SORT_RETRY_SKIPPED": "off",
    "INTAKE_PARALLEL_READS": "off",
    "INTAKE_LINK_CHECK_PARALLEL": "off",
    "INTAKE_SORT_WORKERS": "3",
    "INTAKE_KEEP_SORT_LABEL": "off",
    "INTAKE_SORT_RESCUE": "off",
    "INTAKE_MAX_READ_PHOTOS": "",
    "GEMINI_IMAGE_RESOLUTION_MAIN_READ": "",
    "INTAKE_SIDE_GEOMETRY": "off",
    "INTAKE_ZONE_WRONG_END": "drop",
    "INTAKE_LINK_CHECK_MAX_CALLS": "2",
    # Photo storage (owner, 23 Nov 2026): the stored JPEG originals re-saved
    # smaller (app/config.py photo_store_compress), added the same way --
    # only as ADDED, only at config.py's default "off" (scripts/
    # test_photo_compress.py checks that default), on api and telegram-bot.
    "PHOTO_STORE_COMPRESS": "off",
    # Phase 1 (report checks): the AI's words in the firm's words
    # (app/reports/firm_words.py), off = every reading as before
    # (test_p1_report_checks checks the default against config.py).
    "INTAKE_FIRM_WORDS": "off",
    # The workshop and the odometer left to the user (owner, 25 Nov 2026;
    # app/reports/user_fields.py), off = every read as before
    # (scripts/test_user_fields.py checks the default against config.py).
    "INTAKE_USER_FIELDS": "off",
    # Detection Round 1 (owner, 25 Nov 2026): A1 the sorter's finds as
    # suggestions, A2 the zone reads' "intact" rule -- each at config.py's
    # default = today's behaviour (scripts/test_detect_r1.py section 0
    # checks them against config.py).
    "INTAKE_SORTER_HINTS": "off",
    "INTAKE_INTACT_RULE": "old",
    # Company AI keys sealed (security review L2, app/ai/company_seal.py):
    # the start-up step for the rows saved plain before, at config.py's
    # default "off" = those rows untouched (scripts/test_company_key_seal.py
    # checks the default against config.py).
    "SEAL_COMPANY_KEYS": "off",
    # Personal-data retention (owner, 29 Nov 2026; app/reports/retention.py),
    # off = nothing of it runs (scripts/test_retention.py checks the default
    # against config.py).
    "RETENTION_CLEANUP": "off",
    # Step 4B, the learned links in shadow (app/parts/learned_links.py): off =
    # nothing built, no case id excluded (scripts/test_learned_links.py checks
    # the default against config.py).
    "LEARNED_LINKS_REBUILD": "off",
    "LEARNED_LINKS_EXCLUDE": "",
    # Step 4C, the learned-link auto-pause (app/parts/link_switches.py): off =
    # nothing paused (scripts/test_measure_4c.py checks the default against
    # config.py).
    "LEARNED_LINKS_AUTO_PAUSE": "off",
    # The L1 rule switches (app/intake/l1_switches.py): off = every rule
    # suggested and checked as before, the profile id unchanged (scripts/
    # test_l1_switch.py section 1 checks the default against config.py).
    "L1_RULE_SWITCHES": "off",
    # The Telegram bot's PDF in the chat and /myreports (owner, 4 Dec 2026;
    # app/channels/tg_pdf.py), off = the chat as before
    # (scripts/test_telegram_ready.py checks the default against config.py).
    "TELEGRAM_PDF_IN_CHAT": "off",
    # Full detection for staff Telegram reports with the chat flow kept
    # (app/intake/telegram_bridge.py, chat_full_on), false = the chat as
    # before (scripts/test_telegram_full_chat.py checks the default against
    # config.py).
    "TELEGRAM_CHAT_FULL_DETECTION": "false",
    # A fixed Gemini seed (app/config.py gemini_seed; structured.call_seed),
    # blank = off = every request as before (scripts/test_gemini_seed.py
    # checks the default against config.py).
    "GEMINI_SEED": "",
    # A chat redraft after words about the damage keeps the parts those
    # words don't name (app/conversation/flow._keep_unnamed_parts, F6), off =
    # the re-read's list as before (scripts/test_telegram_redraft_photos.py
    # section 29 checks the default against config.py).
    "TELEGRAM_KEEP_UNNAMED_PARTS": "off",
    # A plate the chat words give, taken from them (flow._plate_from_words,
    # F4), and the AI's story cleaned (flow._clean_story, F5), off = as
    # before (section 30 of the same script checks the defaults).
    "TELEGRAM_PLATE_FROM_WORDS": "off",
    "TELEGRAM_STORY_CLEAN": "off",
    # The plate given against the plate the AI read (flow.check_plate, M4),
    # off = no check, as before (section 30 of the same script checks the
    # default against config.py).
    "TELEGRAM_PLATE_CHECK": "off",
    # A plain parking sensor's Annex A end (app/parts/prefill.sensor_end,
    # c3), off = Annex A as before (scripts/test_small_batch_11.py section 2
    # checks the default against config.py).
    "ANNEX_SENSOR_END": "off",
    # The zone-only suggestions' scope (app/config.py intake_zone_suggest_scope;
    # app/intake/zone_scope.py), blank = "all" = every zone suggestion as
    # before (scripts/test_zone_suggest_scope.py checks the default against
    # config.py).
    "INTAKE_ZONE_SUGGEST_SCOPE": "",
}
NEW_ENV_SERVICES = ("api", "telegram-bot")

# Hardening (owner, 26 Nov 2026; branch ops/harden): production's own memory
# and CPU caps (the staging override keeps its smaller ones; the parts-worker
# keeps its 512M), the bot-service code mounted read-only, and nginx pinned
# by digest. Each may appear only with exactly this value -- nginx's image as
# any tag pinned by a sha256 digest, so a Dependabot digest refresh needs no
# change here.
_CODE_RO = "bind:<repo>/apps/bot-service/app:/app/app:ro"


def _caps(memory: str, cpus: str) -> dict:
    return {"resources": {"limits": {"memory": memory, "cpus": cpus}}}


EXPECTED_PROD_HARDENING = {
    "services.api.deploy": _caps("4G", "2.0"),
    "services.telegram-bot.deploy": _caps("2G", "1.5"),
    "services.dashboard.deploy": _caps("1G", "1.0"),
    "services.nginx.deploy": _caps("128M", "0.5"),
    "services.api.volumes": ["volume:infra_bot_data:/app/storage", _CODE_RO, "volume:infra_ai_secrets:/app/secrets"],
    "services.telegram-bot.volumes": ["volume:infra_bot_data:/app/storage", _CODE_RO,
                                      "volume:infra_ai_secrets:/app/secrets:ro"],
    "services.nginx.image": re.compile(r"nginx:[\w.-]+@sha256:[0-9a-f]{64}"),
    # Section 5: an init as PID 1 where Chromium runs (safety review L4).
    "services.api.init": True,
    "services.telegram-bot.init": True,
    # Section 6 (S-M7): who runs them -- root unless infra/.env says carlink,
    # as before (the image's own user is now carlink: compose keeps root).
    "services.api.user": "root",
    "services.telegram-bot.user": "root",
}


def _hardening(difference) -> bool:
    """One of the hardening changes, with exactly its value."""
    path, _before, after = difference
    want = EXPECTED_PROD_HARDENING.get(path)
    if want is None:
        return False
    if isinstance(want, re.Pattern):
        return isinstance(after, str) and want.fullmatch(after) is not None
    return after == want


def _check_hardening(found, label: str) -> None:
    got = {d[0] for d in found if _hardening(d)}
    check(got == set(EXPECTED_PROD_HARDENING), label, f"missing or different: {sorted(set(EXPECTED_PROD_HARDENING) - got)}")


def _new_switch(difference) -> bool:
    """One of the release's new switch lines, added at its default."""
    path, before, after = difference
    for svc in NEW_ENV_SERVICES:
        prefix = f"services.{svc}.environment."
        if path.startswith(prefix):
            name = path[len(prefix):]
            return (name in EXPECTED_PROD_NEW_ENV and before == "<absent>"
                    and after == EXPECTED_PROD_NEW_ENV[name])
    return False


def _check_new_switches(found, label: str) -> None:
    added = {d[0] for d in found if _new_switch(d)}
    want = {f"services.{svc}.environment.{name}" for svc in NEW_ENV_SERVICES for name in EXPECTED_PROD_NEW_ENV}
    check(added == want, label, f"missing {sorted(want - added)}")


# Retired switches (chore/retire-dead-switches, Dec 2026): lines production's
# compose passed to api and telegram-bot at their default, taken out with
# their setting and its code. Each may appear only as REMOVED, from exactly
# this value. A server's infra/.env that still sets one is harmless: compose
# no longer passes it, and the app ignores a setting it doesn't have
# (config.Settings, extra="ignore"; scripts/test_prod_profile_unchanged.py).
EXPECTED_PROD_RETIRED_ENV = {
    "INTAKE_CHECK_MODE": "off",  # the re-check of the suggestions (ai/check.py)
}


def _retired_switch(difference) -> bool:
    """One of the retired switches' lines, removed from its default."""
    path, before, after = difference
    for svc in NEW_ENV_SERVICES:
        prefix = f"services.{svc}.environment."
        if path.startswith(prefix):
            name = path[len(prefix):]
            return (name in EXPECTED_PROD_RETIRED_ENV and before == EXPECTED_PROD_RETIRED_ENV[name]
                    and after == "<absent>")
    return False


def _check_retired_switches(found, label: str) -> None:
    gone = {d[0] for d in found if _retired_switch(d)}
    want = {f"services.{svc}.environment.{name}" for svc in NEW_ENV_SERVICES for name in EXPECTED_PROD_RETIRED_ENV}
    check(gone == want, label, f"missing {sorted(want - gone)}")


def check(cond, label: str, detail: str = "") -> bool:
    if cond:
        PASSED[0] += 1
        print(f"    ok   {label}")
    else:
        FAILURES.append(label)
        print(f"    FAIL {label}" + (f"\n         {detail}" if detail else ""))
    return bool(cond)


def text(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def render(files: list[str], env: dict, project=None) -> dict:
    return cr.render([(f, text(f)) for f in files], env, project)


def prod_unchanged() -> None:
    print("\n1. production's compose, before vs after")
    snapshot = json.loads((HERE / "prod-compose.render.json").read_text(encoding="utf-8"))
    env = dict(cr.PROD_ENV_DEFAULTS)
    after = render([cr.PROD_FILE], env)
    found = cr.diff(snapshot, after)
    unexpected = [d for d in found
                  if d[0] not in EXPECTED_PROD_CHANGES and d[0] not in EXPECTED_OPS_CHANGES
                  and not _new_switch(d) and not _retired_switch(d) and not _hardening(d)]
    check(not unexpected, "with the prod env defaults, nothing differs but the expected PUBLIC_BASE_URL default"
          " (and the release's new switch lines, added at their defaults, the retired ones taken out, the"
          " hardening, and the images and healthchecks: section 4)",
          "; ".join(f"{p}: {b!r} -> {a!r}" for p, b, a in unexpected))
    _check_new_switches(found, f"api and telegram-bot each get the {len(EXPECTED_PROD_NEW_ENV)} new switch lines,"
                               " at their defaults (off / keep / drop / 3 / 2 / blank)")
    _check_retired_switches(found, f"api and telegram-bot each lose the {len(EXPECTED_PROD_RETIRED_ENV)} retired switch"
                                   " line(s), from their defaults")
    _check_hardening(found, "hardening: caps api 4G/2, telegram-bot 2G/1.5, dashboard 1G/1, nginx 128M/0.5;"
                            " the code read-only in api and telegram-bot; nginx pinned by digest;"
                            " an init in api and telegram-bot")
    check(after["services"]["parts-worker"].get("deploy") == {"resources": {"limits": {"memory": "512M"}}},
          "parts-worker keeps its own 512M cap", repr(after["services"]["parts-worker"].get("deploy")))
    for path in EXPECTED_PROD_CHANGES:
        got = dict((p, a) for p, _, a in found).get(path)
        check(got == LIVE_URL, f"{path} defaults to the live address", repr(got))

    names = {svc: body["container_name"] for svc, body in after["services"].items()}
    check(names == {"api": "carlink_api", "dashboard": "carlink_dashboard", "nginx": "carlink_nginx",
                    "parts-worker": "carlink_parts_worker", "telegram-bot": "carlink_telegram_bot"},
          "the five production container names are unchanged", repr(names))
    check(after["name"] == "infra", "the project is still 'infra' (the live infra_* volumes)", after["name"])
    check(sorted(after["volumes"]) == ["infra_ai_secrets", "infra_bot_data", "infra_parts_data"],
          "the same three volumes", repr(sorted(after["volumes"])))
    check(after["services"]["nginx"].get("ports") == ["127.0.0.1:8080:80"], "nginx still on 127.0.0.1:8080",
          repr(after["services"]["nginx"].get("ports")))

    # A server's infra/.env with every variable this file reads (placeholders).
    full = dict(env, PUBLIC_BASE_URL="https://example.invalid", NGINX_PORT="8080", NGINX_BIND="127.0.0.1",
                GEMINI_MODEL_CHAIN="m1,m2", CATALOGUE_ENABLED="true", CATALOGUE_WORKER_TOKEN="placeholder",
                INTAKE_READ_MODE="zones", INTAKE_LINKS="on", INTAKE_LINK_CHECK="lite")
    before_full = cr.render([(cr.PROD_FILE, _snapshot_source())], full) if _snapshot_source() else None
    if before_full is not None:
        found = cr.diff(before_full, render([cr.PROD_FILE], full))
        others = [d for d in found if not _new_switch(d) and not _retired_switch(d) and not _hardening(d)
                  and d[0] not in EXPECTED_OPS_CHANGES]
        check(not others, "with a full infra/.env (PUBLIC_BASE_URL set), production renders exactly as before"
              " (but the release's new switch lines at their defaults, the retired ones taken out, and the"
              " hardening)", repr(others[:3]))
        _check_new_switches(found, "with a full infra/.env: the same new switch lines, nothing else")
        _check_retired_switches(found, "with a full infra/.env: the same retired switch lines taken out")
        _check_hardening(found, "with a full infra/.env: the same hardening")
    else:
        print("    skip the full-.env comparison: no git history here (the snapshot check above still ran)")

    try:
        render([cr.PROD_FILE], {"TELEGRAM_BOT_TOKEN": "x"})
        check(False, "production still refuses to render without GEMINI_API_KEY")
    except cr.RenderError:
        check(True, "production still refuses to render without GEMINI_API_KEY")
    no_bot = render([cr.PROD_FILE], {"GEMINI_API_KEY": "x"})
    check(no_bot["services"]["api"]["environment"]["TELEGRAM_BOT_TOKEN"] == "",
          "without a Telegram token it renders (empty): a staging stack runs without a bot (deploy.sh still demands it for production)")


SHARED_FILE = "infra/docker-compose.ai-shared.yml"
STAGING_FILE = "infra/docker-compose.staging.yml"
SHARED_MOUNT = "bind:/opt/carlink-ai-shared:/app/ai-shared"
LANE_VARS = {"GEMINI_SHARED_QUOTA_DIR", "GEMINI_QUOTA_DAY_LIMITS", "GEMINI_STAGING_MAX_PER_MINUTE",
             "GEMINI_QUOTA_MINUTE_BUDGET", "GEMINI_QUOTA_PROD_PER_MINUTE",
             "GEMINI_STAGING_WINDOW_SHARE", "GEMINI_STAGING_DAY_MAX", "GEMINI_STAGING_MODEL_RESERVE",
             "GEMINI_STAGING_PROD_BUSY"}


def shared_override() -> None:
    print("\n2. production + the shared AI folder override")
    env = dict(cr.PROD_ENV_DEFAULTS)
    prod = render([cr.PROD_FILE], env)
    both = render([cr.PROD_FILE, SHARED_FILE], env)
    allowed = {f"services.{svc}.environment.{v}" for svc in ("api", "telegram-bot") for v in LANE_VARS}
    allowed |= {"services.api.volumes", "services.telegram-bot.volumes"}
    found = cr.diff(prod, both)
    check(found and all(p in allowed for p, _, _ in found),
          "it changes only api's and telegram-bot's lane settings and volumes",
          repr([p for p, _, _ in found if p not in allowed]))
    for svc in ("api", "telegram-bot"):
        before, after = prod["services"][svc]["volumes"], both["services"][svc]["volumes"]
        check(after == before + [SHARED_MOUNT], f"{svc}: the host folder is added at /app/ai-shared, the rest kept",
              repr(after))
        e = both["services"][svc]["environment"]
        check(e.get("GEMINI_SHARED_QUOTA_DIR") == "/app/ai-shared" and "GEMINI_QUOTA_LANE" not in e,
              f"{svc}: GEMINI_SHARED_QUOTA_DIR set, lane left at the app's default (prod)")
    check(both["services"]["parts-worker"] == prod["services"]["parts-worker"]
          and both["services"]["dashboard"] == prod["services"]["dashboard"]
          and both["services"]["nginx"] == prod["services"]["nginx"],
          "dashboard, nginx and parts-worker are untouched")
    moved = render([cr.PROD_FILE, SHARED_FILE], dict(env, CARLINK_AI_SHARED_DIR="/srv/ai"))
    check("bind:/srv/ai:/app/ai-shared" in moved["services"]["api"]["volumes"],
          "CARLINK_AI_SHARED_DIR moves the host folder")


def staging_env() -> dict:
    env = cr.read_env_file(REPO / "infra" / "staging.env.example")
    check(env.get("GEMINI_API_KEY") == "" and env.get("TELEGRAM_BOT_TOKEN") == ""
          and env.get("CATALOGUE_WORKER_TOKEN") == "",
          "staging.env.example holds no secret values")
    env["GEMINI_API_KEY"] = "placeholder-gemini-key"
    return env


def staging_stack() -> None:
    print("\n3. the staging stack beside production")
    env = staging_env()
    files = [cr.PROD_FILE, STAGING_FILE, SHARED_FILE]
    st = render(files, env)
    prod = render([cr.PROD_FILE], dict(cr.PROD_ENV_DEFAULTS))
    check(st["name"] == "carlink-staging", "project carlink-staging", st["name"])
    no_name = {k: v for k, v in env.items() if k != "COMPOSE_PROJECT_NAME"}
    check(render(files, no_name)["name"] == "carlink-staging",
          "still carlink-staging without COMPOSE_PROJECT_NAME (the override's name:), never 'infra'")
    names = {s: b["container_name"] for s, b in st["services"].items()}
    prod_names = {b["container_name"] for b in prod["services"].values()}
    check(all(n.startswith("carlink_staging_") for n in names.values()), "every container is carlink_staging_*",
          repr(names))
    check(not (set(names.values()) & prod_names), "no container name is production's")
    check(set(st["volumes"]) == {"carlink-staging_ai_secrets", "carlink-staging_bot_data", "carlink-staging_parts_data"}
          and not (set(st["volumes"]) & set(prod["volumes"])), "its own volumes, none of production's",
          repr(sorted(st["volumes"])))
    check(list(st["networks"]) == ["carlink-staging_default"], "its own network")
    check(st["services"]["nginx"].get("ports") == ["127.0.0.1:8081:80"], "nginx on 127.0.0.1:8081 only",
          repr(st["services"]["nginx"].get("ports")))
    used_vols = [v for b in st["services"].values() for v in b.get("volumes") or [] if v.startswith("volume:")]
    check(used_vols and all(v.startswith("volume:carlink-staging_") for v in used_vols),
          "every named volume a service mounts is staging's", repr(used_vols))

    total = 0
    for svc, body in st["services"].items():
        limits = ((body.get("deploy") or {}).get("resources") or {}).get("limits") or {}
        check(body.get("restart") == "unless-stopped" and body.get("oom_score_adj") == 500
              and limits.get("memory") and limits.get("cpus"),
              f"{svc}: unless-stopped, oom_score_adj 500, memory {limits.get('memory')} and cpus {limits.get('cpus')} capped")
        mem = str(limits.get("memory", "0"))
        total += int(mem[:-1]) if mem.endswith("M") else int(float(mem[:-1]) * 1024) if mem.endswith("G") else 0
    check(7000 <= total <= 7300, f"worst case about 7.1 GB of memory ({total} MB, everything on)")
    # The api's memory as production's (QA-G4-11): a staging test of a big
    # case means what it would in production. The 15 GB line below is a
    # tripwire, not a promise of room: with both stacks at every cap at once
    # only about 1 GB of the VM's 16 would be left for the system, Solv and
    # Xero, which isn't enough. What keeps production safe is that caps are
    # ceilings, not use (about 0.5 GB idle in all), that staging's heavy
    # tests run at a quiet hour watching free -m (infra/README.md), and that
    # if memory ever ran out, staging's oom_score_adj 500 has the kernel stop
    # staging first. Raising any cap past the line means looking again.
    prod_limits = {svc: ((b.get("deploy") or {}).get("resources") or {}).get("limits") or {}
                   for svc, b in prod["services"].items()}
    check(st["services"]["api"]["deploy"]["resources"]["limits"]["memory"] == prod_limits["api"].get("memory") == "4G",
          "staging's api has production's memory cap (4G)",
          f"staging {st['services']['api']['deploy']['resources']['limits']}, production {prod_limits['api']}")
    prod_total = 0
    for limits in prod_limits.values():
        mem = str(limits.get("memory", "0"))
        prod_total += int(mem[:-1]) if mem.endswith("M") else int(float(mem[:-1]) * 1024) if mem.endswith("G") else 0
    check(prod_total + total <= 15 * 1024, f"both stacks at every cap at once: {prod_total} + {total} ="
          f" {prod_total + total} MB, at most 15 GB of the VM's 16 (a tripwire, not room: at every cap at once"
          " about 1 GB would be left for the system, Solv and Xero; raise a cap: look again)")
    check(st["services"]["telegram-bot"].get("profiles") == ["telegram"]
          and st["services"]["parts-worker"].get("profiles") == ["catalogue"]
          and not any(st["services"][s].get("profiles") for s in ("api", "dashboard", "nginx")),
          "the bot and the parts worker only on request (profiles telegram / catalogue)")
    check(not any(b.get("profiles") for b in prod["services"].values()), "production has no profiles (all five run)")

    for svc in ("api", "telegram-bot"):
        e = st["services"][svc]["environment"]
        want = {"GEMINI_QUOTA_LANE": "staging", "GEMINI_SHARED_QUOTA_DIR": "/app/ai-shared",
                "GEMINI_MAX_REQUESTS_PER_MINUTE": "4", "CARLINK_STACK": "staging",
                "PUBLIC_BASE_URL": "https://carlink-staging.34-16-92-98.sslip.io", "TELEGRAM_BOT_TOKEN": ""}
        got = {k: e.get(k) for k in want}
        check(got == want, f"{svc}: staging lane, shared folder, pace 4/min, staging URL, no bot token", repr(got))
        check(SHARED_MOUNT in st["services"][svc]["volumes"], f"{svc}: the shared AI folder is mounted")
    check(env.get("TELEGRAM_PDF_IN_CHAT") == "off"
          and all(st["services"][svc]["environment"].get("TELEGRAM_PDF_IN_CHAT") == "off" for svc in ("api", "telegram-bot")),
          "the bot's PDF-in-chat switch: off in staging's template and its render")
    check(env.get("TELEGRAM_CHAT_FULL_DETECTION") == "false"
          and all(st["services"][svc]["environment"].get("TELEGRAM_CHAT_FULL_DETECTION") == "false"
                  for svc in ("api", "telegram-bot")),
          "the bot's full-detection-in-chat switch: false in staging's template and its render (true for the trial)")
    check(env.get("TELEGRAM_KEEP_UNNAMED_PARTS") == "off"
          and all(st["services"][svc]["environment"].get("TELEGRAM_KEEP_UNNAMED_PARTS") == "off"
                  for svc in ("api", "telegram-bot")),
          "the chat's keep-unnamed-parts switch: off in staging's template and its render (on for the trial)")
    for name in ("TELEGRAM_PLATE_FROM_WORDS", "TELEGRAM_STORY_CLEAN", "TELEGRAM_PLATE_CHECK"):
        check(env.get(name) == "off"
              and all(st["services"][svc]["environment"].get(name) == "off" for svc in ("api", "telegram-bot")),
              f"the chat's {name} switch: off in staging's template and its render (on for the trial)")
    check(env.get("ANNEX_SENSOR_END") == "off"
          and all(st["services"][svc]["environment"].get("ANNEX_SENSOR_END") == "off" for svc in ("api", "telegram-bot")),
          "Annex A's parking sensor end switch: off in staging's template and its render (on for the trial)")
    bot_store = [v for v in st["services"]["telegram-bot"].get("volumes") or [] if v.endswith(":/app/storage")]
    check(bot_store == ["volume:carlink-staging_bot_data:/app/storage"]
          and bot_store[0] in st["services"]["api"]["volumes"],
          "staging's bot reads the PDFs staging's api writes (its bot_data volume, never production's)", repr(bot_store))

    # Parity: apart from what staging changes on purpose, each service is
    # production's (same build, command, image source, the same flags).
    staged_keys = {"container_name", "restart", "oom_score_adj", "deploy", "profiles", "labels", "volumes", "image"}
    staged_env = LANE_VARS | {"GEMINI_QUOTA_LANE", "GEMINI_MAX_REQUESTS_PER_MINUTE", "GEMINI_MIN_CALL_INTERVAL_SECONDS",
                              "CARLINK_STACK", "PUBLIC_BASE_URL", "TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY",
                              "CATALOGUE_ENABLED", "CATALOGUE_WORKER_TOKEN"}
    flags_env = dict(cr.PROD_ENV_DEFAULTS, **{k: v for k, v in env.items() if k not in staged_env})
    prod_same_flags = render([cr.PROD_FILE], flags_env)
    for svc, body in st["services"].items():
        p = prod_same_flags["services"][svc]
        a = {k: v for k, v in body.items() if k not in staged_keys and k != "environment"}
        b = {k: v for k, v in p.items() if k not in staged_keys and k != "environment"}
        ea = {k: v for k, v in (body.get("environment") or {}).items() if k not in staged_env}
        eb = {k: v for k, v in (p.get("environment") or {}).items() if k not in staged_env}
        check(a == b and ea == eb, f"{svc}: otherwise the same as production (build, command, flags)",
              repr(cr.diff(b, a) + cr.diff(eb, ea))[:300])
    check(st["services"]["parts-worker"]["deploy"]["resources"]["limits"]["memory"] == "512M",
          "parts-worker keeps production's 512M cap")
    # Production's own caps (hardening, 26 Nov) don't reach staging: the
    # override's values win, unchanged.
    staging_caps = {svc: (body.get("deploy") or {}).get("resources", {}).get("limits")
                    for svc, body in st["services"].items()}
    check(staging_caps == {"api": {"memory": "4G", "cpus": "1.0"}, "telegram-bot": {"memory": "2G", "cpus": "0.5"},
                           "dashboard": {"memory": "512M", "cpus": "0.5"}, "nginx": {"memory": "64M", "cpus": "0.25"},
                           "parts-worker": {"memory": "512M", "cpus": "0.25"}},
          "staging keeps its own caps, not production's", repr(staging_caps))
    for svc in ("api", "telegram-bot"):
        check(_CODE_RO in st["services"][svc]["volumes"], f"{svc}: staging runs the code read-only too, as production")

    for var, why in (("CARLINK_NAME", "production's container names"), ("NGINX_PORT", "production's port 8080")):
        try:
            render(files, {k: v for k, v in env.items() if k != var})
            check(False, f"without {var} the staging files refuse to render (no fallback to {why})")
        except cr.RenderError:
            check(True, f"without {var} the staging files refuse to render (no fallback to {why})")


def _snapshot_source() -> str | None:
    """master's prod compose file from git (c91a2c8), when this checkout has
    the history; None in a shallow CI checkout."""
    import subprocess
    for ref in ("c91a2c80a821ca41858154fb3fdde53979491938", "origin/master"):
        try:
            return cr.git_show(ref, cr.PROD_FILE)
        except (subprocess.CalledProcessError, OSError):
            continue
    return None


def ops_safety() -> None:
    print("\n4. ops safety: release-tagged images and container healthchecks")
    env = dict(cr.PROD_ENV_DEFAULTS)
    prod = render([cr.PROD_FILE], env)
    tagged = render([cr.PROD_FILE], dict(env, CARLINK_RELEASE="0123456789ab"))
    for svc, short in OPS_IMAGES.items():
        check(prod["services"][svc].get("image") == f"carlink-{short}:latest"
              and tagged["services"][svc].get("image") == f"carlink-{short}:0123456789ab",
              f"{svc}: image carlink-{short}:<CARLINK_RELEASE> (:latest only without deploy.sh)",
              repr((prod["services"][svc].get("image"), tagged["services"][svc].get("image"))))
        check(tagged["services"][svc].get("build"), f"{svc}: still built from its own folder (build: kept)")
    check(tagged["services"]["nginx"].get("image") == prod["services"]["nginx"].get("image")
          and "0123456789ab" not in str(tagged["services"]["nginx"].get("image")),
          "nginx's image is not release-tagged (it isn't built)")
    staging = render([cr.PROD_FILE, STAGING_FILE, SHARED_FILE], dict(staging_env(), CARLINK_RELEASE="0123456789ab"))
    st_images = {s: b.get("image") for s, b in staging["services"].items() if s in OPS_IMAGES}
    check(st_images and all(str(i).startswith("carlink_staging-") and i.endswith(":0123456789ab")
                            for i in st_images.values())
          and not set(st_images.values()) & {b.get("image") for b in tagged["services"].values()},
          "staging's images are its own (carlink_staging-*), never production's tags", repr(st_images))
    # C1: the release reaches the api and the bot (their AI runs stamp it),
    # on both stacks; "unknown" from a bare `docker compose`; nothing else
    # gets it.
    release = {name: {s: (b.get("environment") or {}).get("CARLINK_RELEASE") for s, b in r["services"].items()}
               for name, r in (("prod default", prod), ("prod", tagged), ("staging", staging))}
    want = {name: {s: (value if s in RELEASE_ENV_SERVICES else None) for s in release[name]}
            for name, value in (("prod default", "unknown"), ("prod", "0123456789ab"), ("staging", "0123456789ab"))}
    check(release == want, "CARLINK_RELEASE reaches api and telegram-bot on production and staging (\"unknown\" "
                           "without deploy.sh), and no other service", repr(release))
    wants = {
        "api": ["CMD", "python", "-m", "app.ops.health", "--http", "http://127.0.0.1:8000/health/deep"],
        "telegram-bot": ["CMD", "python", "-m", "app.ops.health"],
    }
    for svc in OPS_HEALTHCHECKED:
        hc = prod["services"][svc].get("healthcheck") or {}
        test = hc.get("test") or []
        check(isinstance(test, list) and test[:1] == ["CMD"] and all(k in hc for k in ("interval", "timeout", "retries", "start_period")),
              f"{svc}: a healthcheck run without a shell (CMD form), with interval/timeout/retries/start_period", repr(hc))
        check("$" not in json.dumps(test), f"{svc}: no compose variable or shell expansion in it")
        if svc in wants:
            check(test == wants[svc], f"{svc}: {' '.join(wants[svc][1:])}", repr(test))
        check(staging["services"].get(svc, {}).get("healthcheck", hc) == hc,
              f"{svc}: staging runs the same healthcheck as production")
    check("node" in prod["services"]["dashboard"]["healthcheck"]["test"]
          and "/login" in json.dumps(prod["services"]["dashboard"]["healthcheck"]["test"]),
          "dashboard: node loads /login (node is what the image surely has)")
    check(prod["services"]["nginx"]["healthcheck"]["test"][1] == "wget"
          and prod["services"]["nginx"]["healthcheck"]["test"][-1] == "http://127.0.0.1/api/health",
          "nginx: busybox wget of /api/health through itself (fails when it can't reach the api)")
    check("healthcheck" not in prod["services"]["parts-worker"], "parts-worker: no healthcheck (it serves nothing)")
    check(all(prod["services"][s]["healthcheck"]["start_period"] == "300s" for s in ("api", "telegram-bot")),
          "api and telegram-bot: 5 minutes of start-up before a failed probe counts (a slow data step, review L8)")
    check(prod["services"]["nginx"]["healthcheck"]["start_period"] == "300s"
          and staging["services"].get("nginx", {}).get("healthcheck", prod["services"]["nginx"]["healthcheck"])
          ["start_period"] == "300s",
          "nginx too (its probe goes through the api): it stays 'starting' while the api starts, never a false"
          " 'unhealthy' after a slow start (third review P3)")
    check(not any("depends_on" in d[0] for d in cr.diff(
              json.loads((HERE / "prod-compose.render.json").read_text(encoding="utf-8")), prod)),
          "depends_on unchanged (no service_healthy conditions: up behaves as before)")


def main() -> int:
    if cr.yaml is None:
        print("FAIL: PyYAML is not installed (pip install pyyaml)")
        return 1
    for section in SECTIONS:
        try:
            section()
        except Exception as exc:  # a crash is a failure, not a pass
            import traceback
            traceback.print_exc()
            FAILURES.append(f"{section.__name__} crashed: {type(exc).__name__}: {exc}")
    print(f"\n{PASSED[0]} passed, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAIL {f}")
    return 1 if FAILURES else 0


# Section 5: the services whose processes launch Chromium (the PDF: the api's
# renders, the bot's Confirm & save). The parts worker has no browser.
CHROMIUM_SERVICES = ("api", "telegram-bot")


def init_reaper() -> None:
    print("\n5. an init as PID 1 where Chromium runs (safety review L4)")
    prod = render([cr.PROD_FILE], dict(cr.PROD_ENV_DEFAULTS))
    shared = render([cr.PROD_FILE, SHARED_FILE], dict(cr.PROD_ENV_DEFAULTS))
    staging = render([cr.PROD_FILE, STAGING_FILE, SHARED_FILE], staging_env())
    for name, r in (("production", prod), ("production + shared AI folder", shared), ("staging", staging)):
        inits = {svc: body.get("init") for svc, body in r["services"].items()}
        want = {svc: (True if svc in CHROMIUM_SERVICES else None) for svc in inits}
        check(inits == want and set(CHROMIUM_SERVICES) <= set(inits),
              f"{name}: init: true for api and telegram-bot (they launch Chromium), none for the others", repr(inits))
    # The YAML boolean, not a string: `docker compose config` refuses
    # init: "true" with a type error.
    check(all(prod["services"][svc]["init"] is True for svc in CHROMIUM_SERVICES),
          "init is the YAML boolean true (not a string)")
    # The bot-service Dockerfile has no ENTRYPOINT of its own (no tini of
    # its own to clash with), and its command is python's, unchanged.
    dockerfile = text("apps/bot-service/Dockerfile")
    check(not re.search(r"(?m)^\s*ENTRYPOINT\b", dockerfile), "the bot-service image has no ENTRYPOINT of its own")
    check(prod["services"]["api"]["command"][:3] == ["python", "-m", "uvicorn"]
          and prod["services"]["telegram-bot"]["command"] == ["python", "-m", "app.main", "--bot-only"],
          "api and telegram-bot run the same commands as before (under the init)")


# Section 6: who runs api and telegram-bot (compose `user:`), and the images'
# own users (Dockerfile USER). nginx: the stock image, out of S-M7's scope.
RUN_AS_SERVICES = ("api", "telegram-bot")
IMAGE_USERS = {"dashboard": ("apps/dashboard/Dockerfile", "node"),
               "parts-worker": ("tools/parts_mcp/Dockerfile", "parts"),
               "api": ("apps/bot-service/Dockerfile", "carlink"),
               "telegram-bot": ("apps/bot-service/Dockerfile", "carlink")}


def _image_user(dockerfile: str) -> str | None:
    """The last USER line of a Dockerfile (the one the image runs as)."""
    users = re.findall(r"(?m)^\s*USER\s+(\S+)", text(dockerfile))
    return users[-1] if users else None


def non_root() -> None:
    print("\n6. who runs each service (S-M7, QA-G13-10)")
    prod = render([cr.PROD_FILE], dict(cr.PROD_ENV_DEFAULTS))
    shared = render([cr.PROD_FILE, SHARED_FILE], dict(cr.PROD_ENV_DEFAULTS))
    senv = staging_env()
    staging = render([cr.PROD_FILE, STAGING_FILE, SHARED_FILE], senv)
    prod_on = render([cr.PROD_FILE, SHARED_FILE], dict(cr.PROD_ENV_DEFAULTS, CARLINK_RUN_AS="carlink"))
    staging_on = render([cr.PROD_FILE, STAGING_FILE, SHARED_FILE], dict(senv, CARLINK_RUN_AS="carlink"))
    for name, r, want in (("production", prod, "root"), ("production + shared AI folder", shared, "root"),
                          ("staging (staging.env.example)", staging, "root"),
                          ("production, CARLINK_RUN_AS=carlink", prod_on, "carlink"),
                          ("staging, CARLINK_RUN_AS=carlink", staging_on, "carlink")):
        users = {svc: body.get("user") for svc, body in r["services"].items()}
        expect = {svc: (want if svc in RUN_AS_SERVICES else None) for svc in users}
        check(users == expect and set(RUN_AS_SERVICES) <= set(users),
              f"{name}: api and telegram-bot run as {want}; no other service has a compose user", repr(users))
    check("CARLINK_RUN_AS=root" in text("infra/staging.env.example").splitlines(),
          "staging.env.example says CARLINK_RUN_AS=root (staging switches by changing it)")
    check(not re.search(r"(?m)^\s*user:", text(STAGING_FILE)) and not re.search(r"(?m)^\s*user:", text(SHARED_FILE)),
          "neither override sets a user: both stacks take it from x-bot-service (the same number in both)")
    try:
        blank = render([cr.PROD_FILE], dict(cr.PROD_ENV_DEFAULTS, CARLINK_RUN_AS=""))["services"]["api"].get("user")
        check(blank == "root", "CARLINK_RUN_AS= (blank) renders root, as unset", repr(blank))
    except cr.RenderError as exc:
        check(False, "CARLINK_RUN_AS= (blank) renders", str(exc))
    for svc, (dockerfile, user) in IMAGE_USERS.items():
        got = _image_user(dockerfile)
        check(got == user and got not in ("root", "0"), f"{svc}: its image runs as {user}, not root ({dockerfile})",
              repr(got))
    dockerfile = text("apps/bot-service/Dockerfile")
    owner = text("apps/bot-service/app/ops/storage_owner.py")
    uid = re.search(r"(?m)^UID = (\d+)", owner)
    gid = re.search(r"(?m)^GID = (\d+)", owner)
    made = re.search(r"groupadd --system --gid (\d+) carlink\s*\\\s*&& useradd --system --uid (\d+) --gid carlink", dockerfile)
    check(bool(uid and gid and made) and (made.group(2), made.group(1)) == (uid.group(1), gid.group(1)) == ("10002", "10002"),
          "the image's carlink user is 10002:10002, the numbers app/ops/storage_owner.py gives the data",
          repr((made and made.groups(), uid and uid.group(1), gid and gid.group(1))))
    check(re.search(r"(?m)^\s*USER\s+parts\s*$", text("tools/parts_mcp/Dockerfile")) is not None
          and "--uid 10001" in text("tools/parts_mcp/Dockerfile"),
          "the parts worker's image is its own user, 10001 (not the carlink user: it never writes bot_data)")
    check("nginx" not in IMAGE_USERS and prod["services"]["nginx"].get("user") is None,
          "nginx: the stock image as before (its master root; out of S-M7's scope)")


SECTIONS = [prod_unchanged, shared_override, staging_stack, ops_safety, init_reaper, non_root]

if __name__ == "__main__":
    sys.exit(main())

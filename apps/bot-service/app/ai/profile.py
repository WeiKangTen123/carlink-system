"""The detection profile (C1; plans/2026-11-26-system-check A1, owner 29 Nov
2026): one short id for the switches that change what the AI finds or
suggests, so a run, a case, an accuracy record and a deploy all say which
switches made them.

    {"id": "3f9c0a1b2c4d", "values": {"gemini_model_chain": "...", "intake_links": "off", ...},
     "lane": "prod", "release": "unknown"}

  id       the first 12 hex of the sha256 of the values (and VERSION),
           written one way: the keys sorted, no spaces. The same values give
           the same id on any machine and on any stack.
  values   each INCLUDED setting by its name, as the app holds it now; a
           model chain written one way ("a,b": no spaces, no empty entries,
           which its callers skip anyway), and a value shaped like a URL or
           a key masked (_value).
  lane     this stack's quota lane (settings.gemini_quota_lane: "prod" or
           "staging"). NOT in the id: see "What the id does not promise".
  release  the code release this process runs (the CARLINK_RELEASE
           environment variable, the commit's first 12 hex, when the deploy
           hands it to the container; else "unknown"). NOT in the id either.

What the id does not promise:

  - The same id on staging and production means the same SWITCHES, not the
    same models answering. The staging lane (ai/quota_guard.py) never sends
    to a model without a known daily limit (gemini_quota_day_limits; today
    that is the strong reading model), so its reads fall to the lite models;
    and it paces its calls more slowly, so a time-boxed step (the linked
    check, a zone read) can run out of time where production would not.
    Each run's stamp says which models answered ("models") and its "lane".
  - The id does not move with the code. A release that changes how the AI's
    answer is used (a merge rule, a side rule, the framing text of an input)
    keeps the id: "release" is stamped beside it, and the deploy log pairs
    each id with its commit.

Known limits:

  - Only the system prompt is hashed per call (app/ai/runs.py prompt_sha).
    Prompt text sent as INPUT (the v2 reading's tail template, the second
    look's and the linked check's framing lines) is not, so an edit there
    changes no hash. The input parts hold case text: they are never hashed.
  - Some INCLUDED settings split the id without changing what is found:
    photo_store_compress (only with intake_read_crops on), intake_parallel_
    reads (the same calls in another order; only with intake_main_read_
    fallback=zones), gemini_store_off (a request field, the same answers)
    and telegram_full_detection (the bot's path only). Over-splitting is
    the safe direction: it never hides a change.
  - State is not in it: the past-case kits that learn_from_signed_off feeds,
    and the parts-catalogue cache, change the suggestions under one id.
  - A case's profile is its newest reading run's (app/reports/knowledge.py
    case_stamp). A step that ran under another profile before a re-read
    (the sort, the zone reads) is not flagged on the case; its own AiRun
    row keeps its own profile.

INCLUDED is the list, explicit on purpose: every setting is either in it or
in EXCLUDED with the reason it is not, and scripts/test_detection_profile.py
fails when a setting is in neither -- a new switch can't silently stay out of
the profile. Never in it: keys, tokens, secrets, URLs, folders, and settings
that only pace or cap the calls (the same requests, sent sooner or later) or
belong to sign-in, storage or housekeeping. INCLUDED_WHEN_ON holds the
switches added since that join the values only once they are on (the L1
rule switches): off, the id is the one made before they existed. RETIRED
holds the INCLUDED names whose settings were removed with their code
(measured as no gain or worse, never on in production): each keeps
the one value it ever had on a stack, so the id is the one made before they
went.

Where it goes (app/reports/knowledge.py): each AI run's stamp (AiRun.
knowledge["profile"], with "lane" and "release"), the case's stamp at filing
and sign-off (data.knowledge), the AI-accuracy row and the part observations
(their knowledge column); GET /system/info shows it, and infra/deploy.sh
records the deployed stack's id (`python -m app.ai.profile` in the api
container).

No AI call, no database, no write: only app.config and the environment, so
the deploy's one-line command is quick and prints nothing else.

    python -m app.ai.profile          # the id
    python -m app.ai.profile --json   # {"id": ..., "values": {...}, "lane": ..., "release": ...}
"""
import hashlib
import json
import os
import re
import sys

from app.config import settings

# Bump when the way the id is made changes (not when a setting is added:
# that changes the values, and so the id, by itself). 2: model chains
# written one way, URL- and key-shaped values masked (review L3, L11).
VERSION = 2
ID_LENGTH = 12
# Where the release comes from, and what it may look like (a commit's first
# 12 hex, or a tag such as v2026.11.29); anything else is "unknown".
RELEASE_ENV = "CARLINK_RELEASE"
UNKNOWN = "unknown"
_RELEASE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,39}")

# Every setting that can change what the AI is asked, how, or what becomes of
# its answer: the reading, the sort, the zone reads, the linked parts, the
# suggestions and their re-check. Grouped as config.py has them.
INCLUDED = (
    # The models of each kind of call, and the switches of the calls themselves
    # (gemini_second_look_chain, gemini_check_chain, gemini_decision_model,
    # gemini_thinking_level_second_look, gemini_thinking_level_check,
    # second_look_enabled: RETIRED).
    "gemini_model_chain",
    "gemini_triage_model_chain",
    "gemini_second_look_chain",
    "gemini_zone_chain",
    "gemini_check_chain",
    "gemini_link_chain",
    "gemini_decision_model",
    "gemini_thinking_level_read",
    "gemini_thinking_level_sort",
    "gemini_thinking_level_second_look",
    "gemini_thinking_level_check",
    "gemini_thinking_level_link",
    "gemini_image_resolution",
    "gemini_image_resolution_main_read",
    "gemini_read_tools",
    "gemini_read_tools_timeout",
    "gemini_read_zoom_hint",
    "gemini_store_off",
    "second_look_enabled",
    # Staff photos sent to the bot: the website's pipeline or the bot's draft.
    "telegram_full_detection",
    # The close-ups the reading gets are cut from the stored original.
    "photo_store_compress",
    # Whether signed-off cases feed the past-case kits the "kit" suggestions
    # come from.
    "learn_from_signed_off",
    # The sort.
    "intake_sort_damage_box",
    "intake_sort_retry_skipped",
    "intake_sort_rescue",
    "intake_sort_prompt",
    "intake_side_geometry",
    # The main read.
    "intake_read_mode",
    "intake_read_crops",
    "intake_read_crops_max",
    "intake_max_read_photos",
    "intake_read_packs",
    "intake_read_prompt",
    "intake_read_anchor",
    "intake_main_read_fallback",
    "intake_parallel_reads",
    "intake_firm_words",
    "intake_user_fields",
    # The zone reads (intake_grid_marks: RETIRED).
    "intake_grid_marks",
    "intake_zone_only",
    "intake_zone_evidence",
    "intake_zone_packs",
    "intake_zone_photo_half",
    "intake_zone_wrong_end",
    # Sides, and what the photo sorter's own words add
    # (intake_side_from_sorter: RETIRED).
    "intake_side_from_sorter",
    "intake_keep_other_side",
    "intake_sorter_hints",
    "intake_intact_rule",
    # The re-check of the suggestions (all four RETIRED).
    "intake_check_mode",
    "intake_check_resolution",
    "intake_check_yes",
    "intake_check_no",
    # The linked parts and the linked check.
    "intake_links",
    "intake_links_max",
    "intake_links_types",
    "intake_links_side",
    "intake_links_unknown_hit",
    "intake_links_intact",
    "intake_links_catalogue",
    "intake_link_check",
    "intake_link_check_max_calls",
    "intake_link_check_parallel",
    "intake_link_hidden_no",
    "intake_link_skill",
    "intake_link_prompt",
    "intake_link_signs",
    "intake_link_order",
    # The car map.
    "intake_car_map",
    "intake_car_map_names",
    "intake_assembly_walk",
    "intake_walk_raise",
    "intake_link_hops",
    "intake_links_order",
    "intake_links_assembly_max",
    "intake_links_stripdown_cap",
    "intake_links_stripdown_max",
    "intake_keep_cut",
)

# Settings removed with their code (chore/retire-dead-switches, Dec 2026):
# {INCLUDED name: its default, the value it was removed at}. Each was
# measured as no gain or worse and never turned on in production (its
# compose never passed it, or passed only the default), so production's ids
# were all made with this value. It stays in the values at that value, in
# its place in INCLUDED, and every id made at the defaults -- production's
# included -- is unchanged. Never edit a value here: those ids would move.
RETIRED = {
    # Grid marks on the zone reads' photos (ai/grid.py): measured worse.
    "intake_grid_marks": False,
    # The sorter's side for a part read on the other side (pipeline.
    # side_from_sorter): no parts added, sides worse (2026-11-10).
    "intake_side_from_sorter": False,
    # The re-check of the suggestions (ai/check.py, ai/decisions.py: the
    # Decisions API and its lite fallback): dropped after its runs failed.
    "intake_check_mode": "off",
    "intake_check_resolution": "medium",
    "intake_check_yes": 0.7,
    "intake_check_no": 0.3,
    "gemini_check_chain": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
    "gemini_decision_model": "gemini-decision-1",
    "gemini_thinking_level_check": None,
    # The second look's own call (ai/second_look.py): off since 9 Nov 2026,
    # its strong models' 20 a day don't fit the free tier.
    "gemini_second_look_chain": "gemini-3.5-flash,gemini-3.6-flash",
    "gemini_thinking_level_second_look": None,
    "second_look_enabled": False,
}

# Switches that join the profile only once they are on: {name: its off
# value}. Off, the setting is not in the values at all, so every id made
# before it existed -- production's today included -- stays as it was; on,
# it joins the values under its name (after INCLUDED's) and the id is new.
# A switch belongs here only when its off value is today's behaviour byte
# for byte (its own test proves it). What it reads from the database (which
# rules are off) is not in the id -- the profile reads no database -- but in
# the knowledge stamp beside it (app/reports/knowledge.py).
INCLUDED_WHEN_ON = {
    # The L1 rule switches (app/intake/l1_switches.py): a rule an admin
    # switched off is no longer suggested nor sent in the linked check.
    "l1_rule_switches": "off",
    # Staff Telegram reports read by the website's pipeline with the chat
    # flow kept (channels/telegram._chat_full_draft): the bot's path only,
    # as telegram_full_detection, so over-splitting -- the safe direction.
    "telegram_chat_full_detection": False,
    # A fixed Gemini seed (GEMINI_SEED: a number, or "photos"; structured.
    # call_seed): the same requests plus generation_config.seed. Off (None:
    # blank, "off" or a bad value) sends none.
    "gemini_seed": None,
    # A redraft after words about the damage never drops a part those words
    # don't name (conversation/flow._keep_unnamed_parts, F6): what becomes
    # of the bot's AI answer.
    "telegram_keep_unnamed_parts": "off",
    # A plate the chat words give, taken from them (flow._plate_from_words,
    # F4), and the AI's story cleaned (flow._clean_story, F5): what goes
    # into the PDF from the bot's AI answer.
    "telegram_plate_from_words": "off",
    "telegram_story_clean": "off",
    # The plate given against the plate the AI read (conversation/flow.
    # check_plate, M4): a neutral line in the PDF and one question in the
    # chat when they differ -- what goes into the PDF from the AI's answer.
    "telegram_plate_check": "off",
    # The zone-only suggestions' scope (intake/zones.scope_suggestions):
    # "impact" offers only the zone suggestions in the reading's impact
    # area. Off ("all"): every zone suggestion, as before.
    "intake_zone_suggest_scope": "all",
}

# Pacing and quota caps never change what a request asks; they can change
# whether it is sent in time (see "What the id does not promise").
_PACING = "pacing: when a request is sent, not what it asks"
_QUOTA = "the shared quota guard's caps: whether a request is sent, never what it asks"
EXCLUDED = {
    "telegram_bot_token": "secret",
    "gemini_api_key": "secret",
    "twilio_account_sid": "secret (WhatsApp)",
    "twilio_auth_token": "secret (WhatsApp)",
    "catalogue_worker_token": "secret",
    "public_base_url": "a URL, for links in the bot's messages",
    "database_url": "where the database is",
    "storage_dir": "a folder",
    "secrets_dir": "a folder",
    "gemini_shared_quota_dir": "a folder (the shared quota guard)",
    "run_background_cleanup": "housekeeping (idle drafts, old uploads)",
    "gemini_min_call_interval_seconds": _PACING,
    "gemini_max_requests_per_minute": _PACING,
    "intake_sort_workers": _PACING + " (sort batches in flight at once; each batch's request is the same)",
    "gemini_quota_lane": "this stack's lane (prod or staging) in the shared quota window: stamped beside the id "
                         "as \"lane\", not in it (it changes which models may answer, not the switches)",
    "gemini_staging_max_per_minute": _QUOTA,
    "gemini_staging_window_share": _QUOTA,
    "gemini_quota_minute_budget": _QUOTA,
    "gemini_quota_prod_per_minute": _QUOTA,
    "gemini_staging_day_max": _QUOTA,
    "gemini_staging_prod_busy": _QUOTA,
    "gemini_staging_model_reserve": _QUOTA,
    "gemini_quota_day_limits": _QUOTA + " (and the extras tier, which no step uses yet)",
    "gemini_quota_tier_model": _QUOTA + " (the extras tier, which no step uses yet)",
    "intake_keep_sort_label": "measurement only: the sorter's own kind kept for the accuracy count",
    "auth_session_idle_hours": "sign-in",
    "auth_session_max_days": "sign-in",
    "auth_cookie_secure": "sign-in",
    "strict_password_rules": "sign-in",
    "min_free_disk_gb": "the disk guard on uploads",
    "pdf_render_timeout_seconds": "how long a PDF render may take: after the reading, never what the AI is asked",
    "enable_api_docs": "the API's own docs pages",
    "catalogue_enabled": "the parts-catalogue look-up after the reading (its cache in the linked parts: "
                         "intake_links_catalogue)",
    "catalogue_makes": "the parts-catalogue look-up after the reading",
    "seal_company_keys": "how company AI keys are stored (sealed at rest, PR #70): the same key reaches Gemini "
                         "either way",
    # Step 4B (app/parts/learned_links.py): a shadow table nothing reads but
    # an admin preview. When it is used (5A) its own switch joins INCLUDED.
    "learned_links_rebuild": "step 4B's daily learned-links table, in shadow: no request, suggestion or case reads it",
    "learned_links_exclude": "step 4B: cases left out of the shadow learned-links counts; no request reads them",
    # Step 4C (app/parts/link_switches.py): pauses learned links, which are
    # in shadow -- only the admin pages read the switches. When learned
    # suggestions are used (5A), their stamp names the switches' state.
    "learned_links_auto_pause": "step 4C: pauses weak shadow learned links (admin pages only); no request, "
                                "suggestion or case reads them",
    "telegram_pdf_in_chat": "whether the Telegram bot sends a filed case's PDF on a tap (app/channels/tg_pdf.py): "
                            "after the reading, never what the AI is asked",
    # c3 (small batch 11): a plain Parking Sensor's Annex A wording and which
    # past lines price it, from the parts the case lists -- after the
    # reading; the damage item and every request stay as they are.
    "annex_sensor_end": "a plain Parking Sensor's Annex A wording and price lines from the case's listed parts "
                        "(app/parts/prefill.sensor_end): after the reading, never what the AI is asked or finds",
}
# Personal-data retention (app/reports/retention.py): what is kept and for how
# long, never what a request asks. Deleting old cases is state, like the
# past-case kits (module docstring, known limits).
_RETENTION = "personal-data retention (how long cases, reporters, accounts and history are kept): not what the AI is asked"
EXCLUDED.update({name: _RETENTION for name in (
    "retention_cleanup", "retention_case_years", "retention_public_reporter_years",
    "retention_disabled_account_years", "retention_history_years", "retention_max_cases_per_run",
    "retention_max_history_per_run")})


# A value with one of these in it is shown masked (review L11): no INCLUDED
# setting should hold a URL or a key, but its name alone can't promise that.
_MASK_IF = ("://", "AIza")
MASKED = "hidden:"


def _value(name: str, value):
    """A setting's value as the profile keeps it: JSON's own types as they
    are, anything else as its text. A model chain (a name ending "_chain")
    written one way -- its entries stripped, the empty ones dropped, as
    every caller reads it (review L3) -- so "a, b" and "a,b" are one
    profile. A text shaped like a URL or a key becomes "hidden:<8 hex>": not
    shown, but a change to it still moves the id."""
    if not (value is None or isinstance(value, (bool, int, float, str))):
        value = str(value)
    if isinstance(value, str):
        if name.endswith("_chain"):
            value = ",".join(e.strip() for e in value.split(",") if e.strip())
        if any(mark in value for mark in _MASK_IF):
            value = MASKED + hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    return value


def values(source=None) -> dict:
    """{name: value} of every INCLUDED setting, in INCLUDED's order, from
    `source` (default: the app's settings) -- a RETIRED one at its frozen
    value; then each INCLUDED_WHEN_ON one that is not off."""
    source = settings if source is None else source
    out = {name: _value(name, RETIRED[name] if name in RETIRED else getattr(source, name, None))
           for name in INCLUDED}
    for name, off in INCLUDED_WHEN_ON.items():
        value = getattr(source, name, off)
        if value is not None and value != off:
            out[name] = _value(name, value)
    return out


def lane(source=None) -> str:
    """This stack's quota lane ("prod" / "staging"; see the module's
    docstring): stamped beside the id, never in it."""
    source = settings if source is None else source
    value = str(getattr(source, "gemini_quota_lane", "") or "").strip().lower()
    return value if value.isalpha() and len(value) <= 20 else UNKNOWN


def release() -> str:
    """The code release this process runs: CARLINK_RELEASE when the deploy
    hands it in and it looks like one, else "unknown". Stamped beside the
    id, never in it."""
    value = (os.environ.get(RELEASE_ENV) or "").strip()
    return value if _RELEASE.fullmatch(value) else UNKNOWN


def id_of(profile_values: dict) -> str:
    """The id of these values (see the module's docstring)."""
    text = json.dumps({"v": VERSION, "values": profile_values}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:ID_LENGTH]


def profile_id(source=None) -> str:
    """The id of the settings now."""
    return id_of(values(source))


def profile(source=None) -> dict:
    """{"id", "values", "lane", "release"} of the settings now (lane and
    release are not in the id)."""
    now = values(source)
    return {"id": id_of(now), "values": now, "lane": lane(source), "release": release()}


def main(argv: list[str]) -> int:
    if "--json" in argv:
        print(json.dumps(profile(), indent=2, sort_keys=True))
    else:
        print(profile_id())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

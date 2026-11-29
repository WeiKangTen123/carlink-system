"""The detection profile (C1; plans/2026-11-26-system-check A1, owner 29 Nov
2026): one short id for every setting that can change what the AI finds or
suggests, so a run, a case, an accuracy record and a deploy all say which
switches made them.

    {"id": "3f9c0a1b2c4d", "values": {"gemini_model_chain": "...", "intake_links": "off", ...}}

  id      the first 12 hex of the sha256 of the values (and VERSION), written
          one way: the keys sorted, no spaces. The same values give the same
          id on any machine, in production and in staging alike (the stack's
          own lane and folders are not in it).
  values  each INCLUDED setting by its name, as the app holds it now (the
          validators in config.py have written it the one way: "a,b" for a
          chain, None for unset).

INCLUDED is the list, explicit on purpose: every setting is either in it or
in EXCLUDED with the reason it is not, and scripts/test_detection_profile.py
fails when a setting is in neither -- a new switch can't silently stay out of
the profile. Never in it: keys, tokens, secrets, URLs, folders, and settings
that only pace or cap the calls (the same requests, sent sooner or later) or
belong to sign-in, storage or housekeeping.

Where it goes (app/reports/knowledge.py): each AI run's stamp (AiRun.
knowledge["profile"]), the case's stamp at filing and sign-off (data.
knowledge["profile"]), the AI-accuracy row and the part observations (their
knowledge column); GET /system/info shows it, and infra/deploy.sh records the
deployed stack's id (`python -m app.ai.profile` in the api container).

No AI call, no database, no write: only app.config, so the deploy's one-line
command is quick and prints nothing else.

    python -m app.ai.profile          # the id
    python -m app.ai.profile --json   # {"id": ..., "values": {...}}
"""
import hashlib
import json
import sys

from app.config import settings

# Bump when the way the id is made changes (not when a setting is added:
# that changes the values, and so the id, by itself).
VERSION = 1
ID_LENGTH = 12

# Every setting that can change what the AI is asked, how, or what becomes of
# its answer: the reading, the sort, the zone reads, the linked parts, the
# suggestions and their re-check. Grouped as config.py has them.
INCLUDED = (
    # The models of each kind of call, and the switches of the calls themselves.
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
    # The zone reads.
    "intake_grid_marks",
    "intake_zone_only",
    "intake_zone_evidence",
    "intake_zone_packs",
    "intake_zone_photo_half",
    "intake_zone_wrong_end",
    # Sides, and what the photo sorter's own words add.
    "intake_side_from_sorter",
    "intake_keep_other_side",
    "intake_sorter_hints",
    "intake_intact_rule",
    # The re-check of the suggestions.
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
    "gemini_quota_lane": "this stack's lane (prod or staging) in the shared quota window",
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
    "enable_api_docs": "the API's own docs pages",
    "catalogue_enabled": "the parts-catalogue look-up after the reading (its cache in the linked parts: "
                         "intake_links_catalogue)",
    "catalogue_makes": "the parts-catalogue look-up after the reading",
}


def _value(value):
    """A setting's value as the profile keeps it: JSON's own types as they
    are, anything else as its text."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def values(source=None) -> dict:
    """{name: value} of every INCLUDED setting, in INCLUDED's order, from
    `source` (default: the app's settings)."""
    source = settings if source is None else source
    return {name: _value(getattr(source, name, None)) for name in INCLUDED}


def id_of(profile_values: dict) -> str:
    """The id of these values (see the module's docstring)."""
    text = json.dumps({"v": VERSION, "values": profile_values}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:ID_LENGTH]


def profile_id(source=None) -> str:
    """The id of the settings now."""
    return id_of(values(source))


def profile(source=None) -> dict:
    """{"id": ..., "values": {...}} of the settings now."""
    now = values(source)
    return {"id": id_of(now), "values": now}


def main(argv: list[str]) -> int:
    if "--json" in argv:
        print(json.dumps(profile(), indent=2, sort_keys=True))
    else:
        print(profile_id())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

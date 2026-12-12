"""Made-up keys and tokens for the test scripts, put together at run time.

Secret scanners (GitHub's secret scanning among them) flag any text shaped
like a Google API key ("AIza" + 35 letters, digits, - or _) or a Telegram
bot token (8-10 digits, ":", 35 more characters), even a made-up one in a
test: each became an open alert someone had to look at (system check S-L1).
So no test writes one out whole. It calls these helpers with the part after
the prefix, which keeps every fake value exactly what it was, and
scripts/check_secret_literals.py fails the suite if a whole one is written
into a tracked file again.

    from fake_secrets import fake_google_key, fake_telegram_token

    os.environ["GEMINI_API_KEY"] = fake_google_key("FakeCompanyKeyForThisTest00000000001")
    TOKEN = fake_telegram_token("123456789", "fake-token-for-these-tests-abcdefghij")

Not a test itself (run_ci_tests.py runs test_*.py and check_*.py only).
"""
from __future__ import annotations

# Split so this file holds no key-shaped text either.
GOOGLE_KEY_PREFIX = "AI" + "za"


def fake_google_key(rest: str) -> str:
    """A made-up Gemini key: "AIza" + rest. 35 characters of rest give a real
    key's shape, which the key-format checks accept."""
    return GOOGLE_KEY_PREFIX + rest


def fake_telegram_token(bot_id: str, rest: str) -> str:
    """A made-up Telegram bot token: "<bot_id>:<rest>"."""
    return f"{bot_id}:{rest}"

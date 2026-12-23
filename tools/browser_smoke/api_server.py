"""The api for the browser smoke, in its own process (stack.py starts it):
apps/bot-service's FastAPI app under uvicorn with every Gemini call
answered by fake_gemini. The environment (throwaway database, storage,
secrets folder, no keys, outside traffic to a dead proxy) is stack.py's.

    python tools/browser_smoke/api_server.py <port>

Its log lines go to stdout as "LEVEL logger: message" (stack.py keeps them
in a file and counts the ERROR lines). Test only, never production.
"""
import logging
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "apps" / "bot-service"))
sys.path.insert(0, str(HERE))

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout)
# As app/main.py: httpx's request lines are noise here.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

import fake_gemini  # noqa: E402

fake_gemini.install()

import uvicorn  # noqa: E402

from app.api.main import app  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning", lifespan="on")

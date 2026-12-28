# Base image pinned by digest as well as tag, so every build starts from the
# same bytes (owner's rule: base images pinned). python:3.13-slim here is
# Python 3.13.18 on Debian trixie, the tag's digest on 12 Dec 2026 (image
# made 24 Nov 2026). Python 3.11 until deps batch 3 (Dependabot #112): the
# lock (requirements.txt), CI and .python-version moved with it.
# Dependabot's docker updates (.github/dependabot.yml) move the digest (and
# the tag) in their own PRs. To refresh by hand, read the tag's current
# digest and paste it after the @:
#   docker buildx imagetools inspect python:3.13-slim     (the "Digest:" line)
# or, without Docker, the Docker-Content-Digest header of
#   https://registry-1.docker.io/v2/library/python/manifests/3.13-slim
# (anonymous token from auth.docker.io; see infra/README.md "Pinned images").
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

WORKDIR /app

# Install Linux system dependencies for Playwright Chromium PDF compilation
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget gnupg curl unzip git build-essential \
    libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
    libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 \
    libasound2 libpango-1.0-0 libpangocairo-1.0-0 \
    && rm -rf /var/lib/apt/lists/*

# The lock, not the ranges: requirements.txt holds every package at one
# exact version with the sha256 of its files (made from requirements.in;
# that file says how). --require-hashes refuses anything else, so a build
# today and a build next week install the same packages -- and the same
# Chromium, which the pinned playwright version decides.
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
# Chromium in one folder every user can read (S-M7), not root's home: the
# api and the bot may run as the carlink user below. Set just before the
# install, so the layers above stay cached.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN playwright install --with-deps chromium

# No .pyc files at run time: the api and bot run app/ from a read-only bind
# mount (infra/docker-compose.prod.yml), where Python can't write
# __pycache__ anyway. Set after the installs above, so the installed
# packages keep the .pyc files pip made for them.
ENV PYTHONDONTWRITEBYTECODE=1

# S-M7 (QA-G13-10): a user of its own instead of root. Its numbers are
# FIXED, 10002:10002 (the parts worker's image uses 10001): the data volumes
# and the shared AI quota folder are owned by number, and production and
# staging -- one image, two stacks -- write the same shared folder, so both
# must be the same user. app/ops/storage_owner.py (run as root by
# infra/deploy.sh before the switch-over) makes the data theirs. Compose
# chooses who runs (CARLINK_RUN_AS in a stack's infra/.env: root, the
# default until a stack is switched over, or carlink); a plain `docker run`
# of this image runs as carlink. HOME is its own (Chromium's and
# fontconfig's caches); the code stays root's, read-only to it.
RUN groupadd --system --gid 10002 carlink \
    && useradd --system --uid 10002 --gid carlink --create-home --home-dir /home/carlink \
       --shell /usr/sbin/nologin carlink

COPY . .
# COPY keeps the build context's modes, which the server checkout's umask
# made: readable by every user here whatever it was (scripts/ runs by
# docker exec as carlink). The mounted app/ is checked by
# app/ops/storage_owner.py before a switch-over (it can't be changed).
RUN chmod -R a+rX /app

USER carlink

EXPOSE 8000

CMD ["python", "-m", "app.main"]

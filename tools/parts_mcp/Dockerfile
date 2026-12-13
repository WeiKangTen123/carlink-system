# The parts-catalogue worker: the "parts-worker" service in
# infra/docker-compose.prod.yml (build context: this folder, tools/parts_mcp).
#
# It claims catalogue look-up jobs from the api over the compose network
# (http://api:8000) and reads the Microfiches catalogues (BMW, MINI, Honda):
# the only container that contacts a parts site. Its page cache and catalogue
# store live in /data, a named volume, so a car looked up once costs nothing
# the next time, across rebuilds.
#
# Base image pinned by digest as well as tag (owner's rule: base images
# pinned): python:3.13-slim here is Python 3.13.18 on Debian trixie, the
# tag's digest on 12 Dec 2026 (image made 24 Nov 2026; Python 3.12 until deps
# batch 3, Dependabot #113: the lock and .python-version moved with it).
# Dependabot's docker updates move the digest in their own PRs; by hand:
# `docker buildx imagetools inspect python:3.13-slim` (the "Digest:" line),
# or infra/README.md "Pinned images".
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PARTS_MCP_DATA_DIR=/data

WORKDIR /app

# Dependencies first, so a code change does not reinstall them. The lock
# (made from requirements-worker.in, which says how): exact versions, each
# file's sha256 checked (--require-hashes).
COPY requirements-worker.txt /tmp/requirements-worker.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements-worker.txt \
    && rm /tmp/requirements-worker.txt

# A user of its own. /data is created here, owned by it, so the named volume
# mounted there starts out writable (Docker copies the owner into a new volume).
RUN groupadd --system --gid 10001 parts \
    && useradd --system --uid 10001 --gid parts --home-dir /data --no-create-home \
       --shell /usr/sbin/nologin parts \
    && mkdir -p /data \
    && chown parts:parts /data

# The package itself (tests, data and PC files stay out: see .dockerignore).
# Owned by root, read-only to the worker.
COPY . /app/parts_mcp

USER parts

# --stay-up: without a token (look-up not set up yet) it says so once and
# idles, instead of exiting and being restarted, and logging, every minute.
CMD ["python", "-m", "parts_mcp.worker", "--stay-up"]

# Node 22 LTS (Node 20 reached end of life on 30 Apr 2026), pinned by digest
# as well as tag, so every build starts from the same bytes: node:22-alpine
# here is Node 22.23.5 on Alpine 3.24, as pulled on 26 Nov 2026. Both stages
# use the same image; CI builds and checks on Node 22 too
# (.github/workflows/ci.yml). Dependabot's docker updates move the digest in
# their own PRs. To refresh by hand, put the tag's current digest after the
# @ on BOTH lines:
#   docker buildx imagetools inspect node:22-alpine     (the "Digest:" line)
# (without Docker: infra/README.md "Pinned images").
FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS builder

WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1

# NEXT_PUBLIC_* vars must be present at build time -- Next.js inlines them
# into the client JS bundle here, not read at container runtime. Passing
# them only via `environment:` in docker-compose (as before) left the
# server-rendered HTML and the client bundle disagreeing on the value,
# which React's hydration then "resolved" by overwriting the server's
# correct URL with the client bundle's stale build-time default.
ARG NEXT_PUBLIC_API_BASE_URL
ARG NEXT_PUBLIC_FILES_BASE_URL
ENV NEXT_PUBLIC_API_BASE_URL=${NEXT_PUBLIC_API_BASE_URL}
ENV NEXT_PUBLIC_FILES_BASE_URL=${NEXT_PUBLIC_FILES_BASE_URL}

RUN npm run build

FROM node:22-alpine@sha256:1314fb30ec37592d5845e5a160d522c0e680972aa534549940b8d73bde88481a AS runner
WORKDIR /app
ENV NODE_ENV=production
ENV NEXT_TELEMETRY_DISABLED=1

# The server runs as the image's own unprivileged "node" user (uid 1000), not
# root. Only .next is its own: Next writes there at run time (.next/cache,
# and pages rebuilt after revalidatePath). The rest stays root-owned and
# read-only to it.
COPY --from=builder --chown=node:node /app/.next ./.next
COPY --from=builder /app/package*.json ./
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/public ./public

USER node

EXPOSE 3000

CMD ["npm", "run", "start"]

# syntax=docker/dockerfile:1.7
# Builds the web app and serves it with Caddy, which is also the stack's TLS edge proxy.
# The build output is static files, so build on the runner's own platform (no emulation).
FROM --platform=$BUILDPLATFORM node:22-alpine AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM caddy:2.11-alpine
LABEL org.opencontainers.image.source="https://github.com/duskglow/ailabox" \
      org.opencontainers.image.description="Ailabox web app and edge proxy" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"
COPY --from=build /src/dist /srv/ailabox
COPY Caddyfile /etc/caddy/Caddyfile

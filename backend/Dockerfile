# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml README.md ./
COPY ailabox ./ailabox
RUN uv venv /opt/ailabox && \
    VIRTUAL_ENV=/opt/ailabox uv pip install --no-cache .

FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/duskglow/ailabox" \
      org.opencontainers.image.description="Ailabox mail API" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"
# Tesseract reads the text in pictures attached to mail, for the scam checks.
RUN apt-get update && \
    apt-get install -y --no-install-recommends tesseract-ocr && \
    rm -rf /var/lib/apt/lists/*
# The group id is fixed: deploy/compose.yaml gives Stalwart's log folder to it.
RUN groupadd --system --gid 999 ailabox && \
    useradd --system --uid 10001 --gid 999 --home /nonexistent ailabox && \
    mkdir -p /var/lib/ailabox/models && chown -R ailabox /var/lib/ailabox
COPY --from=build /opt/ailabox /opt/ailabox
ENV PATH="/opt/ailabox/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    AILABOX_CONFIG=/etc/ailabox/ailabox.toml
USER ailabox
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"
ENTRYPOINT ["ailabox"]
CMD ["serve"]

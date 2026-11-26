# syntax=docker/dockerfile:1.7
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml README.md ./
COPY neutron ./neutron
RUN uv venv /opt/neutron && \
    VIRTUAL_ENV=/opt/neutron uv pip install --no-cache .

FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/duskglow/neutron" \
      org.opencontainers.image.description="Neutron mail API" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"
RUN useradd --system --uid 10001 --home /nonexistent neutron
COPY --from=build /opt/neutron /opt/neutron
ENV PATH="/opt/neutron/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    NEUTRON_CONFIG=/etc/neutron/neutron.toml
USER neutron
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"
ENTRYPOINT ["neutron"]
CMD ["serve"]

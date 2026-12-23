FROM node:22-alpine AS web
WORKDIR /web
COPY hub/frontend/package.json hub/frontend/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY hub/frontend/ ./
RUN npm run build

FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY hub/backend/pyproject.toml hub/backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY hub/backend/custodian ./custodian
RUN uv sync --frozen --no-dev --no-editable
COPY --from=web /web/dist ./web
RUN useradd --system --uid 10001 custodian && mkdir /data && chown custodian /data
USER custodian
ENV CUSTODIAN_DATA_DIR=/data CUSTODIAN_STATIC_DIR=/app/web PATH=/app/.venv/bin:$PATH
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD ["python", "-c", "import urllib.request as r; r.urlopen('http://127.0.0.1:8080/healthz')"]
CMD ["custodian-hub"]

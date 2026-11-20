# syntax=docker/dockerfile:1.7
# Build context: repository root.  docker compose -f docker/compose.yaml build
ARG APP=projects/PRJ-202609-002/source-worktrees/private-retention-20261010-r1
# Base images; point at a mirror when Docker Hub rate-limits (e.g. mirror.gcr.io/library).
ARG LIBRARY=docker.io/library

# ---------------------------------------------------------------- frontend
FROM ${LIBRARY}/node:22-alpine AS frontend
ARG APP
WORKDIR /src
COPY ${APP}/frontend/package.json ${APP}/frontend/package-lock.json ./
# Optional corporate/proxy CA: docker build --secret id=extra_ca,src=ca.crt ...
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi; \
    npm ci --no-audit --no-fund
COPY ${APP}/frontend/ ./
RUN npm run build -- --outDir /src/dist --emptyOutDir

# ---------------------------------------------------------------- python deps
FROM ${LIBRARY}/python:3.12-slim AS deps
ARG APP
COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /opt/erp/${APP}
COPY ${APP}/pyproject.toml ${APP}/uv.lock ./
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export SSL_CERT_FILE=/run/secrets/extra_ca; fi; \
    uv sync --frozen --no-dev --no-install-project --python /usr/local/bin/python3.12

# ---------------------------------------------------------------- runtime
FROM ${LIBRARY}/python:3.12-slim AS runtime
ARG APP
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    ERP_DATA_ROOT=/data ERP_BIND=127.0.0.1 ERP_PORT=8000
RUN useradd --system --uid 10001 --home-dir /nonexistent erp \
 && mkdir -p /data && chown erp:erp /data
# Domain sources keep their relative layout: app.py resolves them from projects/.
COPY projects/PRJ-202609-003/integration /opt/erp/projects/PRJ-202609-003/integration
COPY projects/PRJ-202609-004/integration /opt/erp/projects/PRJ-202609-004/integration
COPY projects/PRJ-202608-006/source/finance-receipts/operations /opt/erp/projects/PRJ-202608-006/source/finance-receipts/operations
COPY projects/PRJ-202608-006/source/finance-receipts/app/src /opt/erp/projects/PRJ-202608-006/source/finance-receipts/app/src
COPY --from=deps /opt/erp/${APP}/.venv /opt/erp/venv
COPY ${APP} /opt/erp/${APP}
COPY --from=frontend /src/dist /opt/erp/${APP}/web/app
WORKDIR /opt/erp/${APP}
ENV PATH=/opt/erp/venv/bin:$PATH
USER erp
EXPOSE 443
HEALTHCHECK --interval=15s --timeout=5s --start-period=40s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4).status == 200 else 1)"
CMD ["python", "-B", "server.py"]

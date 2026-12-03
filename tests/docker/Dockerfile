# Test runner image. Build context is the repo root (see compose.yaml).

# The tracker, minified by the Makefile's recipe.
FROM node:24-alpine AS tracker
RUN apk add --no-cache make
WORKDIR /app
COPY Makefile ./
COPY src/passerby/web/static/t.js src/passerby/web/static/
RUN make tracker

FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy \
    PATH=/app/.venv/bin:$PATH
WORKDIR /app

# Dependencies first, so editing code doesn't reinstall them.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-install-project

COPY src src
COPY --from=tracker /app/src/passerby/web/static/t.min.js src/passerby/web/static/
COPY tests tests
COPY alembic.ini ./
RUN uv sync --frozen

CMD ["pytest", "-q", "-p", "no:randomly"]

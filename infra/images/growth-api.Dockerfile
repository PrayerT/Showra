FROM ghcr.io/astral-sh/uv:0.8.15 AS uv

FROM docker.m.daocloud.io/library/python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PATH=/app/services/growth_api/.venv/bin:$PATH \
    GROWTH_DISABLE_DOTENV=1

RUN groupadd --system --gid 10002 showra-growth \
    && useradd --system --uid 10002 --gid showra-growth --home-dir /app showra-growth \
    && mkdir -p /app/services/growth_api /app/services/growth_api/staticfiles \
    && chown -R showra-growth:showra-growth /app

COPY --from=uv /uv /uvx /bin/
WORKDIR /app/services/growth_api

COPY --chown=showra-growth:showra-growth services/growth_api/pyproject.toml services/growth_api/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
RUN uv run playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright

COPY --chown=showra-growth:showra-growth services/growth_api/ ./
RUN chown -R showra-growth:showra-growth /app/services/growth_api

USER showra-growth
RUN uv sync --frozen --no-dev \
    && python manage.py collectstatic --noinput

EXPOSE 8001
CMD ["uvicorn", "config.asgi:application", "--host", "0.0.0.0", "--port", "8001", "--workers", "2", "--proxy-headers", "--forwarded-allow-ips", "*"]

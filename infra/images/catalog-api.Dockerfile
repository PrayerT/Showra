FROM ghcr.io/astral-sh/uv:0.8.15 AS uv

FROM docker.m.daocloud.io/library/python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/app/services/api/.venv/bin:$PATH

RUN groupadd --system --gid 10001 showra \
    && useradd --system --uid 10001 --gid showra --home-dir /app showra \
    && mkdir -p /app/services/api/media/private /app/services/api/staticfiles \
    && chown -R showra:showra /app

COPY --from=uv /uv /uvx /bin/
WORKDIR /app/services/api

COPY --chown=showra:showra services/api/pyproject.toml services/api/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY --chown=showra:showra services/api/ ./
COPY --chown=showra:showra packages/model_schemas/ /app/packages/model_schemas/

USER showra
RUN uv sync --frozen --no-dev \
    && python manage.py collectstatic --noinput

EXPOSE 8000
CMD ["uvicorn", "config.asgi:application", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--proxy-headers", "--forwarded-allow-ips", "*"]

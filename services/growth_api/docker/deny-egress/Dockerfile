FROM docker.m.daocloud.io/temporalio/temporal@sha256:cf86707827fac99e4d1c4a47dc11b105382d796199c7bd41fb3213fb0471628e AS temporal

FROM docker.m.daocloud.io/library/python@sha256:646fb0bca3dd3ea1bcc6feb72c17ed16eed6e10cffc732fcc1478bd3e7f02d7b

ARG PYPI_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

ENV ALL_PROXY= \
    DJANGO_SETTINGS_MODULE=config.deny_egress_settings \
    GROWTH_DENY_EGRESS_GATE=1 \
    GROWTH_DISABLE_DOTENV=1 \
    GROWTH_TEMPORAL_ADDRESS=127.0.0.1:7233 \
    GROWTH_TEMPORAL_NAMESPACE=showra-growth-dry-run-v1 \
    GROWTH_TEMPORAL_TASK_QUEUE=showra-growth-portfolio-offline-replay-v1 \
    HOME=/tmp \
    HTTP_PROXY= \
    HTTPS_PROXY= \
    NO_PROXY= \
    PATH=/app/.venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin \
    PIP_INDEX_URL=${PYPI_INDEX_URL} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_DEFAULT_INDEX=${PYPI_INDEX_URL} \
    UV_NO_PROGRESS=1 \
    all_proxy= \
    http_proxy= \
    https_proxy= \
    no_proxy=

COPY --from=temporal /usr/local/bin/temporal /usr/local/bin/temporal

RUN python -m pip install --no-cache-dir --index-url "${PYPI_INDEX_URL}" "uv==0.8.15"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project && uv cache clean

COPY manage.py ./
COPY audit ./audit
COPY common ./common
COPY config ./config
COPY experiments ./experiments
COPY growth_runtime ./growth_runtime
COPY journeys ./journeys
COPY market_research ./market_research
COPY organizations ./organizations
COPY portfolio ./portfolio
COPY providers ./providers
COPY team_runtime ./team_runtime
COPY teams ./teams
COPY webhooks ./webhooks
COPY tests/fixtures ./tests/fixtures
COPY docker/deny-egress/entrypoint.sh /usr/local/bin/showra-growth-deny-egress

RUN chmod 0555 /usr/local/bin/showra-growth-deny-egress \
    && useradd --system --uid 10001 --no-create-home growth-gate \
    && chown -R growth-gate:growth-gate /app

USER 10001:10001

ENTRYPOINT ["/usr/local/bin/showra-growth-deny-egress"]

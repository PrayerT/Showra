import os
import sys
from pathlib import Path

import environ
from corsheaders.defaults import default_headers

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parent.parent

env = environ.Env(
    GROWTH_ENV=(str, "development"),
    GROWTH_DEBUG=(bool, False),
    GROWTH_ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    GROWTH_CORS_ALLOWED_ORIGINS=(list, ["http://localhost:5174"]),
    GROWTH_RUNTIME_AUTODISPATCH=(bool, True),
    GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY=(int, 100),
    GROWTH_CATALOG_SERVICE_TOKEN_TTL_SECONDS=(int, 120),
    GROWTH_CATALOG_HTTP_TIMEOUT_SECONDS=(float, 10.0),
    GROWTH_CATALOG_HTTP_MAX_RESPONSE_BYTES=(int, 2_000_000),
    GROWTH_CATALOG_TLS_REQUIRED=(bool, False),
    GROWTH_CATALOG_ALLOWED_PLAIN_HTTP_HOSTS=(list, []),
    GROWTH_LIVE_PAGE_CONTENT_ENABLED=(bool, False),
    GROWTH_DOWNSTREAM_TARGET_ENABLED=(bool, False),
    GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY=(str, ""),
    GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED=(bool, False),
    GROWTH_CANONICAL_QUALIFICATION_COMMIT_BATCH_SIZE=(int, 25),
    GROWTH_OFFICIAL_CANONICAL_SINK_READINESS_ENABLED=(bool, False),
)
disable_repository_dotenv = (
    os.environ.get("GROWTH_DISABLE_DOTENV", "").strip().lower()
    in {
        "1",
        "true",
        "yes",
    }
    or "run_growth_agent_worker" in sys.argv
    or "run_growth_live_research_worker" in sys.argv
)
if not disable_repository_dotenv:
    environ.Env.read_env(REPO_ROOT / ".env")

SECRET_KEY = env(
    "GROWTH_SECRET_KEY",
    default="unsafe-growth-development-key-change-before-production",
)
DEBUG = env("GROWTH_DEBUG")
GROWTH_ENV = env("GROWTH_ENV").strip().lower()
ALLOWED_HOSTS = env("GROWTH_ALLOWED_HOSTS")

if GROWTH_ENV == "production" and SECRET_KEY.startswith("unsafe-growth-development-key"):
    raise RuntimeError("GROWTH_SECRET_KEY must be explicitly configured in production")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "rest_framework_simplejwt",
    "common",
    "organizations",
    "audit",
    "teams.apps.TeamsConfig",
    "team_runtime.apps.TeamRuntimeConfig",
    "growth_runtime.apps.GrowthRuntimeConfig",
    "portfolio.apps.PortfolioConfig",
    "experiments.apps.ExperimentsConfig",
    "journeys.apps.JourneysConfig",
    "market_research.apps.MarketResearchConfig",
    "webhooks.apps.WebhooksConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "common.middleware.RequestIdMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    }
]

if database_url := env(
    "GROWTH_DATABASE_URL",
    default="postgresql://showra:showra@localhost:5432/showra_growth",
):
    database_config = env.db_url_config(database_url)
    database_config["CONN_MAX_AGE"] = 60
    DATABASES = {"default": database_config}
else:
    raise RuntimeError("GROWTH_DATABASE_URL 不能为空。")

# Legacy owner-backed control-plane identity. Empty is an intentional
# fail-closed default; production network dispatch never uses this connection.
GROWTH_LIVE_SHADOW_CONTROL_PLANE_DB_ROLE = env(
    "GROWTH_LIVE_SHADOW_CONTROL_PLANE_DB_ROLE",
    default="",
)

# The post-intent network broker has its own direct-login PostgreSQL role and
# connection pool.  It receives EXECUTE on three SECURITY DEFINER RPCs only;
# it must never fall back to the owner-backed default database connection.
if live_shadow_broker_database_url := env(
    "GROWTH_LIVE_SHADOW_BROKER_DATABASE_URL",
    default="",
):
    live_shadow_broker_database_config = env.db_url_config(live_shadow_broker_database_url)
    live_shadow_broker_database_config["CONN_MAX_AGE"] = 0
    live_shadow_broker_database_options = live_shadow_broker_database_config.setdefault(
        "OPTIONS", {}
    )
    live_shadow_broker_server_options = str(
        live_shadow_broker_database_options.get("options", "")
    ).strip()
    live_shadow_broker_database_options.update(
        {
            "connect_timeout": 3,
            "options": " ".join(
                part
                for part in (
                    live_shadow_broker_server_options,
                    (
                        "-c statement_timeout=5000 "
                        "-c lock_timeout=2000 "
                        "-c transaction_timeout=8000 "
                        "-c idle_in_transaction_session_timeout=8000"
                    ),
                )
                if part
            ),
        }
    )
    DATABASES["live_shadow_broker"] = live_shadow_broker_database_config

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

if GROWTH_ENV == "production":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = True
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = env.int("GROWTH_SECURE_HSTS_SECONDS", default=3600)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False

CORS_ALLOWED_ORIGINS = env("GROWTH_CORS_ALLOWED_ORIGINS")
CORS_ALLOW_HEADERS = (*default_headers, "idempotency-key", "x-organization-id")

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "EXCEPTION_HANDLER": "common.exceptions.growth_exception_handler",
}

REDIS_URL = env("GROWTH_REDIS_URL", default="redis://localhost:6379/1")
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 15 * 60
CELERY_TASK_ALWAYS_EAGER = env.bool("GROWTH_CELERY_EAGER", default=False)
# This independently gated module only dispatches/reconciles short commands;
# Temporal remains the sole owner of Agent and page-Activity execution.
CELERY_IMPORTS = ("growth_runtime.tasks",)
CELERY_BEAT_SCHEDULE = {
    "growth-runtime-dispatch-outbox": {
        "task": "growth.runtime.dispatch_pending_outbox",
        "schedule": 2.0,
    },
    "growth-runtime-reconcile-bindings": {
        "task": "growth.runtime.reconcile_open_bindings",
        "schedule": 5.0,
    },
    "growth-runtime-materialize-live-research-rounds": {
        "task": "growth.runtime.materialize_pending_live_research_rounds",
        "schedule": 2.0,
    },
    "growth-runtime-materialize-doubao-continuations": {
        "task": "growth.runtime.materialize_pending_doubao_continuations",
        "schedule": 2.0,
    },
    "growth-runtime-materialize-pilot-checkpoints": {
        "task": "growth.runtime.materialize_pending_pilot_checkpoints",
        "schedule": 30.0,
    },
    "growth-runtime-reconcile-live-page-content-orphans": {
        "task": "growth.runtime.reconcile_live_page_content_orphans",
        "schedule": 30.0,
    },
    "growth-runtime-reconcile-live-page-content-lifecycle": {
        "task": "growth.runtime.reconcile_live_page_content_lifecycle",
        "schedule": 30.0,
    },
    "growth-runtime-reconcile-live-page-content-dispatches": {
        "task": "growth.runtime.reconcile_pending_live_page_content_dispatches",
        "schedule": 30.0,
    },
    "growth-runtime-reconcile-official-canonical-sink-readiness": {
        "task": "growth.runtime.reconcile_official_canonical_sink_readiness",
        "schedule": 60.0,
    },
    "growth-runtime-reconcile-downstream-target-dispatches": {
        "task": "growth.runtime.reconcile_downstream_target_dispatches",
        "schedule": 30.0,
    },
    "growth-journeys-reconcile-canonical-qualifications": {
        "task": "growth.journeys.reconcile_canonical_qualifications",
        "schedule": 60.0,
    },
    "growth-portfolio-reconcile-catalog": {
        "task": "growth.portfolio.dispatch_catalog_reconciliations",
        "schedule": 300.0,
    },
    "growth-portfolio-poll-catalog-events": {
        "task": "growth.portfolio.dispatch_catalog_event_polls",
        "schedule": 15.0,
    },
}

GROWTH_TEMPORAL_ADDRESS = env(
    "GROWTH_TEMPORAL_ADDRESS",
    default="127.0.0.1:7233",
)
GROWTH_TEMPORAL_NAMESPACE = env(
    "GROWTH_TEMPORAL_NAMESPACE",
    default="showra-growth-dry-run-v1",
)
GROWTH_TEMPORAL_TASK_QUEUE = env(
    "GROWTH_TEMPORAL_TASK_QUEUE",
    default="showra-growth-agent-dry-run-v1",
)
GROWTH_RUNTIME_AUTODISPATCH = env("GROWTH_RUNTIME_AUTODISPATCH")
GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY = env("GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY")
GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED = env(
    "GROWTH_CANONICAL_QUALIFICATION_JOURNEY_ENABLED"
)
GROWTH_CANONICAL_QUALIFICATION_COMMIT_BATCH_SIZE = env(
    "GROWTH_CANONICAL_QUALIFICATION_COMMIT_BATCH_SIZE"
)
GROWTH_OFFICIAL_CANONICAL_SINK_READINESS_ENABLED = env(
    "GROWTH_OFFICIAL_CANONICAL_SINK_READINESS_ENABLED"
)
# Advisory LLM (GROWTH_LLM_PROVIDER/API_KEY/BASE_URL/MODEL) 由
# growth_runtime.llm 直接从 os.environ 读取——Temporal workflow 沙箱内模块
# 导入期不得访问 LazySettings 代理对象，故不在此定义（配置见 .env.example）。

GROWTH_CATALOG_API_BASE_URL = env(
    "GROWTH_CATALOG_API_BASE_URL",
    default="http://127.0.0.1:8000/api/v1",
)
GROWTH_CATALOG_SERVICE_SIGNING_KEY = env(
    "GROWTH_CATALOG_SERVICE_SIGNING_KEY",
    default="",
)
GROWTH_CATALOG_SERVICE_TOKEN_TTL_SECONDS = env("GROWTH_CATALOG_SERVICE_TOKEN_TTL_SECONDS")
GROWTH_CATALOG_HTTP_TIMEOUT_SECONDS = env("GROWTH_CATALOG_HTTP_TIMEOUT_SECONDS")
GROWTH_CATALOG_HTTP_MAX_RESPONSE_BYTES = env("GROWTH_CATALOG_HTTP_MAX_RESPONSE_BYTES")
GROWTH_CATALOG_TLS_REQUIRED = env("GROWTH_CATALOG_TLS_REQUIRED")
GROWTH_CATALOG_ALLOWED_PLAIN_HTTP_HOSTS = env("GROWTH_CATALOG_ALLOWED_PLAIN_HTTP_HOSTS")
GROWTH_SHOWROOM_PUBLIC_ORIGIN = env(
    "GROWTH_SHOWROOM_PUBLIC_ORIGIN",
    default="",
)
GROWTH_LIVE_PAGE_CONTENT_ENABLED = env("GROWTH_LIVE_PAGE_CONTENT_ENABLED")
GROWTH_DOWNSTREAM_TARGET_ENABLED = env("GROWTH_DOWNSTREAM_TARGET_ENABLED")
GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY = env("GROWTH_DOWNSTREAM_DISCOVERY_CANDIDATE_FACTORY")

# Corporate SMTP ChannelProvider deployment binding.  The adapter factory must
# still validate the complete immutable binding with ``SmtpChannelConfig``;
# these defaults keep every real customer-side send disabled and never select a
# console/no-op backend as a fallback.
GROWTH_SMTP_ENABLED = env.bool("GROWTH_SMTP_ENABLED", default=False)
GROWTH_SMTP_EXECUTION_MODE = env("GROWTH_SMTP_EXECUTION_MODE", default="")
GROWTH_SMTP_HOST = env("GROWTH_SMTP_HOST", default="")
GROWTH_SMTP_PORT = env.int("GROWTH_SMTP_PORT", default=465)
GROWTH_SMTP_TLS_MODE = env("GROWTH_SMTP_TLS_MODE", default="IMPLICIT_TLS")
GROWTH_SMTP_USERNAME = env("GROWTH_SMTP_USERNAME", default="")
GROWTH_SMTP_PASSWORD = env("GROWTH_SMTP_PASSWORD", default="")
GROWTH_SMTP_SENDER_ADDRESS = env("GROWTH_SMTP_SENDER_ADDRESS", default="")
GROWTH_SMTP_SENDER_DISPLAY_NAME = env("GROWTH_SMTP_SENDER_DISPLAY_NAME", default="")
GROWTH_SMTP_SENDER_IDENTITY_REF = env("GROWTH_SMTP_SENDER_IDENTITY_REF", default="")
GROWTH_SMTP_REPLY_TO_ADDRESS = env("GROWTH_SMTP_REPLY_TO_ADDRESS", default="")
GROWTH_SMTP_REGIONS = env.list("GROWTH_SMTP_REGIONS", default=[])
GROWTH_SMTP_DAILY_LIMIT = env.int("GROWTH_SMTP_DAILY_LIMIT", default=0)
GROWTH_SMTP_TIMEOUT_SECONDS = env.int("GROWTH_SMTP_TIMEOUT_SECONDS", default=30)
GROWTH_SMTP_SANDBOX_ALLOWLIST = env.list("GROWTH_SMTP_SANDBOX_ALLOWLIST", default=[])
GROWTH_SMTP_LIVE_SEND_ENABLED = env.bool("GROWTH_SMTP_LIVE_SEND_ENABLED", default=False)

# Webhook secrets are deployment bindings, never repository defaults.  Each
# execution mode reads its own key map; a missing map fails closed with 503.
# DRY_RUN keys pin a Scenario; LIVE keys must stay Scenario-free (LIVE events
# carry no scenario) and are configured only after the client authorizes the
# real channel/webhook in-product.
GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS = env.json(
    "GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS",
    default={},
)
GROWTH_LIVE_WEBHOOK_SIGNING_KEYS = env.json(
    "GROWTH_LIVE_WEBHOOK_SIGNING_KEYS",
    default={},
)
GROWTH_WEBHOOK_MAX_AGE_SECONDS = env.int("GROWTH_WEBHOOK_MAX_AGE_SECONDS", default=300)
GROWTH_WEBHOOK_MAX_BODY_BYTES = env.int("GROWTH_WEBHOOK_MAX_BODY_BYTES", default=65_536)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": "common.logging.RequestIdFilter"}},
    "formatters": {"json": {"()": "common.logging.JsonFormatter"}},
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "filters": ["request_id"],
            "formatter": "json",
        }
    },
    "root": {"handlers": ["console"], "level": "INFO"},
}

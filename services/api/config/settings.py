from pathlib import Path

import environ
from corsheaders.defaults import default_headers

BASE_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BASE_DIR.parent.parent

env = environ.Env(
    SHOWRA_ENV=(str, "development"),
    SHOWRA_DEBUG=(bool, False),
    SHOWRA_ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1", "10.0.2.2"]),
    SHOWRA_CORS_ALLOWED_ORIGINS=(list, ["http://localhost:3000", "http://localhost:5173"]),
    SHOWRA_PUBLIC_ORIGIN=(str, "http://localhost:3000"),
)
environ.Env.read_env(REPO_ROOT / ".env")

SECRET_KEY = env(
    "SHOWRA_SECRET_KEY",
    default="unsafe-development-key-change-before-production-32-bytes",
)
DEBUG = env("SHOWRA_DEBUG")
SHOWRA_ENV = env("SHOWRA_ENV").strip().lower()
ALLOWED_HOSTS = list(dict.fromkeys([*env("SHOWRA_ALLOWED_HOSTS"), "10.0.2.2"]))

if SHOWRA_ENV == "production" and SECRET_KEY.startswith("unsafe-development-key"):
    raise RuntimeError("SHOWRA_SECRET_KEY must be explicitly configured in production")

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
    "channels",
    "domains.accounts",
    "domains.capture",
    "domains.products",
    "domains.assets",
    "domains.channels.apps.ChannelsConfig",
    "domains.integrations",
    "domains.ai",
    "domains.pages",
    "domains.inquiries",
    "domains.analytics",
    "domains.transactions.apps.TransactionsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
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

if database_url := env("SHOWRA_DATABASE_URL", default=""):
    database_config = env.db_url_config(database_url)
    database_config["CONN_MAX_AGE"] = 60
    DATABASES = {"default": database_config}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

if SHOWRA_ENV == "production":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = True
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = env.int("SHOWRA_SECURE_HSTS_SECONDS", default=3600)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False

CORS_ALLOWED_ORIGINS = env("SHOWRA_CORS_ALLOWED_ORIGINS")
CORS_ALLOW_HEADERS = (
    *default_headers,
    "idempotency-key",
    "x-operator-reason",
    "x-organization-id",
    "x-page-password",
)
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "EXCEPTION_HANDLER": "domains.common.api.showra_exception_handler",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.CursorPagination",
    "PAGE_SIZE": 50,
}

SHOWRA_PUBLIC_ORIGIN = env("SHOWRA_PUBLIC_ORIGIN").rstrip("/")
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "/media/"
SHOWRA_STORAGE_BACKEND = env("SHOWRA_STORAGE_BACKEND", default="local")
SHOWRA_MAX_UPLOAD_BYTES = env.int("SHOWRA_MAX_UPLOAD_BYTES", default=250 * 1024 * 1024)

REDIS_URL = env("SHOWRA_REDIS_URL", default="redis://localhost:6379/0")
CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60
CELERY_TASK_ALWAYS_EAGER = env.bool("SHOWRA_CELERY_EAGER", default=False)
CELERY_TASK_EAGER_PROPAGATES = False
CELERY_BEAT_SCHEDULE = {
    "catalog-product-snapshot-repair": {
        "task": "domains.products.dispatch_catalog_product_snapshot_repairs",
        "schedule": 60.0,
    },
    "inventory-provider-schedules": {
        "task": "domains.integrations.tasks.run_scheduled_inventory_syncs",
        "schedule": 60.0,
    },
    "inventory-alert-evaluation": {
        "task": "domains.integrations.tasks.evaluate_inventory_connection_alerts",
        "schedule": 300.0,
    },
}
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL]},
    }
}

SHOWRA_MODEL_PROVIDER = env("SHOWRA_MODEL_PROVIDER", default="dashscope")
SHOWRA_MODEL_ROUTING_PATH = Path(
    env(
        "SHOWRA_MODEL_ROUTING_PATH",
        default=str(REPO_ROOT / "packages/model_schemas/model-routing.yaml"),
    )
)
DASHSCOPE_API_KEY = env("DASHSCOPE_API_KEY", default="")
DASHSCOPE_WORKSPACE_ID = env("DASHSCOPE_WORKSPACE_ID", default="")
DASHSCOPE_REGION = env("DASHSCOPE_REGION", default="cn-beijing")
SHOWRA_ASR_MODEL = env("SHOWRA_ASR_MODEL", default="qwen3-asr-flash-realtime")
SHOWRA_ASR_TICKET_TTL_SECONDS = env.int("SHOWRA_ASR_TICKET_TTL_SECONDS", default=60)
SHOWRA_MODEL_IMAGE_MAX_BYTES = env.int(
    "SHOWRA_MODEL_IMAGE_MAX_BYTES",
    default=7 * 1024 * 1024,
)
SHOWRA_MODEL_AUDIO_MAX_BYTES = env.int(
    "SHOWRA_MODEL_AUDIO_MAX_BYTES",
    default=10 * 1024 * 1024,
)
SHOWRA_ENABLE_3D = env.bool("SHOWRA_ENABLE_3D", default=False)
TRIPO_API_KEY = env("TRIPO_API_KEY", default="")
TRIPO_REGION = env("TRIPO_REGION", default="global")
TRIPO_API_BASE_URL = env(
    "TRIPO_API_BASE_URL",
    default="https://api.tripo3d.ai/v2/openapi",
)
TRIPO_ALLOWED_DOWNLOAD_HOSTS = env.list(
    "TRIPO_ALLOWED_DOWNLOAD_HOSTS",
    default=["tripo3d.ai"],
)

EMAIL_BACKEND = env(
    "SHOWRA_EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = env("SHOWRA_EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("SHOWRA_EMAIL_PORT", default=25)
EMAIL_HOST_USER = env("SHOWRA_EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("SHOWRA_EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("SHOWRA_EMAIL_USE_TLS", default=False)
DEFAULT_FROM_EMAIL = env("SHOWRA_DEFAULT_FROM_EMAIL", default="notifications@showra.local")
SHOWRA_PAGE_ACCESS_TTL_SECONDS = env.int("SHOWRA_PAGE_ACCESS_TTL_SECONDS", default=900)
SHOWRA_CATALOG_SERVICE_SIGNING_KEY = env(
    "SHOWRA_CATALOG_SERVICE_SIGNING_KEY",
    default="",
)
SHOWRA_CATALOG_SERVICE_TOKEN_MAX_AGE_SECONDS = env.int(
    "SHOWRA_CATALOG_SERVICE_TOKEN_MAX_AGE_SECONDS",
    default=300,
)
SHOWRA_IDENTITY_PROVIDER_VERIFY_URL = env(
    "SHOWRA_IDENTITY_PROVIDER_VERIFY_URL",
    default="",
)
SHOWRA_IDENTITY_SERVICE_SIGNING_KEY = env(
    "SHOWRA_IDENTITY_SERVICE_SIGNING_KEY",
    default="",
)
SHOWRA_IDENTITY_PROVIDER_TIMEOUT_SECONDS = env.float(
    "SHOWRA_IDENTITY_PROVIDER_TIMEOUT_SECONDS",
    default=5.0,
)

# Pilot managed-inventory runtime. These values are intentionally server-only:
# the owner experience never receives or submits the underlying WMS endpoint or
# credential. A single configured runtime must be bound to exactly one Showra
# organization so its inventory cannot be exposed across tenants.
SHOWRA_MANAGED_INVENTORY_ORGANIZATION = env(
    "SHOWRA_MANAGED_INVENTORY_ORGANIZATION",
    default="",
)
SHOWRA_MANAGED_INVENTORY_BASE_URL = env(
    "SHOWRA_MANAGED_INVENTORY_BASE_URL",
    default="",
)
SHOWRA_MANAGED_INVENTORY_API_TOKEN = env(
    "SHOWRA_MANAGED_INVENTORY_API_TOKEN",
    default="",
)
SHOWRA_MANAGED_INVENTORY_SOURCE_TIMEZONE = env(
    "SHOWRA_MANAGED_INVENTORY_SOURCE_TIMEZONE",
    default="Asia/Shanghai",
)
SHOWRA_MANAGED_INVENTORY_VERIFY_SSL = env.bool(
    "SHOWRA_MANAGED_INVENTORY_VERIFY_SSL",
    default=True,
)

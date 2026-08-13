import os

# The test process must never inherit repository or shell LIVE model settings.
# Agent modules construct their model bindings at import time, so isolate the
# environment before importing the base settings (and before it can load .env).
os.environ["GROWTH_DISABLE_DOTENV"] = "1"
os.environ["GROWTH_LLM_PROVIDER"] = "offline"
os.environ.pop("GROWTH_LLM_API_KEY", None)
os.environ.pop("DASHSCOPE_API_KEY", None)

from .settings import *  # noqa: E402,F403

DATABASES = {  # noqa: F405
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}
CELERY_TASK_ALWAYS_EAGER = True
GROWTH_RUNTIME_AUTODISPATCH = False

# Deliberately test-only and admitted only for the matching signing context.
GROWTH_DRY_RUN_WEBHOOK_TEST_SECRET = "showra-growth-dry-run-webhook-test-secret-v1"
GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS = {}
GROWTH_LIVE_WEBHOOK_TEST_SECRET = "showra-growth-live-webhook-test-secret-v1"
GROWTH_LIVE_WEBHOOK_SIGNING_KEYS = {}

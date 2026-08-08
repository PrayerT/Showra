from .settings import *  # noqa: F403

DATABASES = {  # noqa: F405
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}
CELERY_TASK_ALWAYS_EAGER = True
GROWTH_RUNTIME_AUTODISPATCH = False

# Deliberately test-only and admitted only for DRY_RUN signing contexts.
GROWTH_DRY_RUN_WEBHOOK_TEST_SECRET = "showra-growth-dry-run-webhook-test-secret-v1"
GROWTH_DRY_RUN_WEBHOOK_SIGNING_KEYS = {}

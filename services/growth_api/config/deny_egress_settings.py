"""Settings for the complementary OS-level OFFLINE_REPLAY acceptance gate.

The gate deliberately uses an ephemeral SQLite file because its container has
no network namespace with which to reach PostgreSQL.  It proves that the formal
Workflow/Worker/application-service path needs no customer-side egress; the
normal PostgreSQL acceptance remains authoritative for locking, RLS, roles, and
tenant isolation.
"""

from pathlib import Path

from .settings import *  # noqa: F403

_DENY_EGRESS_DATABASE = Path("/tmp/showra-growth-deny-egress.sqlite3")

DATABASES = {  # noqa: F405
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": _DENY_EGRESS_DATABASE,
        "OPTIONS": {"timeout": 30},
    }
}
CELERY_TASK_ALWAYS_EAGER = True
GROWTH_RUNTIME_AUTODISPATCH = False

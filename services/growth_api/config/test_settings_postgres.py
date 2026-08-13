# Run PostgreSQL-gated integration tests against the local dockerized DB.
# Usage:
#   GROWTH_LIVE_SHADOW_CONTROL_PLANE_DB_ROLE=showra \
#   GROWTH_POSTGRES_TEST_DATABASE_NAME=test_showra_growth_agent_name \
#   uv run pytest tests/test_account_discovery_integration.py \
#     --ds=config.test_settings_postgres
import re

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F403
from .test_settings import *  # noqa: F403

DATABASES = {  # noqa: F405
    "default": env.db_url_config(  # noqa: F405
        env(  # noqa: F405
            "GROWTH_DATABASE_URL", default="postgresql://showra:showra@localhost:5432/showra_growth"
        )
    )
}
postgres_test_database_name = env(  # noqa: F405
    "GROWTH_POSTGRES_TEST_DATABASE_NAME",
    default="test_showra_growth",
)
if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,62}", postgres_test_database_name) is None:
    raise ImproperlyConfigured(
        "GROWTH_POSTGRES_TEST_DATABASE_NAME must be a canonical PostgreSQL identifier"
    )
DATABASES["default"]["TEST"] = {"NAME": postgres_test_database_name}  # noqa: F405

# Keep the broker's direct-login identity in PostgreSQL integration tests while
# making it a mirror of the owner-created test database.  ``test_settings``
# deliberately replaces ``DATABASES`` with SQLite, so importing it above would
# otherwise discard the production broker alias and make the exact-operation
# RPC fence impossible to exercise under PostgreSQL.
if live_shadow_broker_database_url := env(  # noqa: F405
    "GROWTH_LIVE_SHADOW_BROKER_DATABASE_URL",
    default="",
):
    live_shadow_broker_database_config = env.db_url_config(  # noqa: F405
        live_shadow_broker_database_url
    )
    live_shadow_broker_database_config["CONN_MAX_AGE"] = 0
    live_shadow_broker_database_config["TEST"] = {"MIRROR": "default"}
    DATABASES["live_shadow_broker"] = live_shadow_broker_database_config

# Run PostgreSQL-gated integration tests against the local dockerized DB.
# Usage:
#   GROWTH_LIVE_SHADOW_CONTROL_PLANE_DB_ROLE=showra \
#   uv run pytest tests/test_account_discovery_integration.py \
#     --ds=config.test_settings_postgres
from .settings import *  # noqa: F403
from .test_settings import *  # noqa: F403

DATABASES = {  # noqa: F405
    "default": env.db_url_config(  # noqa: F405
        env(  # noqa: F405
            "GROWTH_DATABASE_URL", default="postgresql://showra:showra@localhost:5432/showra_growth"
        )
    )
}
DATABASES["default"]["TEST"] = {"NAME": "test_showra_growth"}  # noqa: F405

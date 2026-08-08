"""Preferred command name for the complete company OFFLINE_REPLAY Worker."""

from .run_growth_portfolio_worker import Command as LegacyCommand


class Command(LegacyCommand):
    help = (
        "Run the complete Slice 2/3 DRY_RUN/OFFLINE_REPLAY company Worker on "
        "its isolated task queue."
    )

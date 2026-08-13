"""Legacy LIVE search-only commands cannot masquerade as the Agent-led runtime."""

from __future__ import annotations

import pytest
from django.core.management.base import CommandError

from market_research.management.commands.run_production_search_round import (
    Command as RunLegacyRoundCommand,
)
from market_research.management.commands.setup_live_pilot import (
    Command as SetupLegacyPilotCommand,
)


def test_legacy_setup_is_disabled_without_explicit_diagnostic_acknowledgement() -> None:
    with pytest.raises(CommandError, match="LEGACY_LIVE_PILOT_SETUP_DISABLED"):
        SetupLegacyPilotCommand().handle()


def test_legacy_round_is_disabled_without_explicit_diagnostic_acknowledgement() -> None:
    with pytest.raises(CommandError, match="LEGACY_LIVE_SEARCH_PATH_DISABLED"):
        RunLegacyRoundCommand().handle()

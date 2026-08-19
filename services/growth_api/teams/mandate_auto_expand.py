"""Deterministic Mandate auto-expansion policy.

This module owns the "meta-boundary" contract.  A user (ORG_ADMIN) sets the
policy on an ACTIVE/PAUSED Mandate; an Agent may then propose a scope change.
The deterministic evaluator below decides whether the proposal stays inside
the user-approved meta-boundary and can therefore auto-activate, or whether it
must be materialized as a DRAFT and wait for ORG_ADMIN activation.

This is intentionally dependency-free and side-effect-free.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

AUTO_EXPAND_POLICY_SCHEMA_V1 = "showra.growth.mandate-auto-expand-policy.v1"

_WILDCARD = "*"

_EXPANDABLE_ALLOWLIST_FIELDS = {
    "allowed_regions",
    "allowed_account_types",
    "allowed_channels",
    "allowed_product_ids",
}

_EXPANDABLE_BLOCKLIST_FIELDS = {
    "blocked_regions",
    "blocked_industries",
}

_EXPANDABLE_NUMERIC_FIELDS = {
    "daily_delivery_limit",
    "max_followups",
    "total_budget",
    "experiment_budget_cap",
    "program_budget_cap",
    "max_active_experiments",
    "max_active_programs",
}

_BUDGET_CEILING_KEYS = {
    "max_total_budget",
    "max_daily_delivery_limit",
    "max_followups",
    "max_experiment_budget_cap",
    "max_program_budget_cap",
    "max_active_experiments",
    "max_active_programs",
}

_REQUIRED_BLOCKLIST_KEYS = {
    "required_blocked_regions",
    "required_blocked_industries",
}

_ALLOWED_POLICY_KEYS = {
    "schema_version",
    "enabled",
    "regions",
    "industries",
    "account_types",
    "channels",
    "product_ids",
    "required_blocked_regions",
    "required_blocked_industries",
    "budget",
}


@dataclass(frozen=True, slots=True)
class AutoExpandDecision:
    allowed: bool
    reason_codes: tuple[str, ...]


class AutoExpandBlocked(ValueError):
    def __init__(self, reason_codes: tuple[str, ...]) -> None:
        self.reason_codes = reason_codes
        super().__init__(";".join(reason_codes))


def _fail(*reason_codes: str) -> None:
    raise AutoExpandBlocked(tuple(reason_codes))


def _canonical_strings(value: object, *, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        _fail(f"{field}_INVALID")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            _fail(f"{field}_INVALID")
        normalized = item.strip()
        if normalized not in result:
            result.append(normalized)
    return result


def _canonical_budget_ceilings(value: object) -> dict[str, str | None]:
    if value is None:
        return {key: None for key in _BUDGET_CEILING_KEYS}
    if not isinstance(value, Mapping):
        _fail("BUDGET_INVALID")
    unknown = set(value) - _BUDGET_CEILING_KEYS
    if unknown:
        _fail("BUDGET_UNKNOWN_KEYS")
    result: dict[str, str | None] = {}
    for key in _BUDGET_CEILING_KEYS:
        raw = value.get(key)
        if raw is None:
            result[key] = None
            continue
        try:
            normalized = Decimal(str(raw))
        except (InvalidOperation, ValueError):
            _fail(f"BUDGET_{key.upper()}_INVALID")
        if normalized < 0:
            _fail(f"BUDGET_{key.upper()}_NEGATIVE")
        result[key] = str(normalized)
    return result


def normalize_auto_expand_policy(value: object) -> dict[str, Any]:
    """Return a canonical policy document or raise AutoExpandBlocked."""

    if value in (None, {}, ""):
        return {
            "schema_version": AUTO_EXPAND_POLICY_SCHEMA_V1,
            "enabled": False,
            "regions": [],
            "industries": [],
            "account_types": [],
            "channels": [],
            "product_ids": [],
            "required_blocked_regions": [],
            "required_blocked_industries": [],
            "budget": {key: None for key in _BUDGET_CEILING_KEYS},
        }
    if not isinstance(value, Mapping):
        _fail("POLICY_INVALID")
    unknown = set(value) - _ALLOWED_POLICY_KEYS
    if unknown:
        _fail("POLICY_UNKNOWN_KEYS")
    if value.get("schema_version") != AUTO_EXPAND_POLICY_SCHEMA_V1:
        _fail("POLICY_SCHEMA_VERSION_INVALID")
    enabled = value.get("enabled", False)
    if not isinstance(enabled, bool):
        _fail("POLICY_ENABLED_INVALID")
    return {
        "schema_version": AUTO_EXPAND_POLICY_SCHEMA_V1,
        "enabled": enabled,
        "regions": _canonical_strings(value.get("regions"), field="POLICY_REGIONS"),
        "industries": _canonical_strings(value.get("industries"), field="POLICY_INDUSTRIES"),
        "account_types": _canonical_strings(
            value.get("account_types"), field="POLICY_ACCOUNT_TYPES"
        ),
        "channels": _canonical_strings(value.get("channels"), field="POLICY_CHANNELS"),
        "product_ids": _canonical_strings(value.get("product_ids"), field="POLICY_PRODUCT_IDS"),
        "required_blocked_regions": _canonical_strings(
            value.get("required_blocked_regions"),
            field="POLICY_REQUIRED_BLOCKED_REGIONS",
        ),
        "required_blocked_industries": _canonical_strings(
            value.get("required_blocked_industries"),
            field="POLICY_REQUIRED_BLOCKED_INDUSTRIES",
        ),
        "budget": _canonical_budget_ceilings(value.get("budget")),
    }


def _region_is_covered(region: str, prefixes: tuple[str, ...]) -> bool:
    if _WILDCARD in prefixes:
        return True
    normalized = region.strip().upper()
    if not normalized:
        return False
    for prefix in prefixes:
        candidate = prefix.strip().upper()
        if normalized == candidate or normalized.startswith(f"{candidate}-"):
            return True
    return False


def _list_expansion_allowed(
    *,
    field: str,
    current: tuple[str, ...],
    proposed: tuple[str, ...],
    allowed: tuple[str, ...],
    required_blocked: tuple[str, ...] = (),
) -> tuple[bool, str]:
    current_set = set(current)
    proposed_set = set(proposed)

    if field in _EXPANDABLE_BLOCKLIST_FIELDS:
        removed = current_set - proposed_set
        if not removed:
            return True, f"{field.upper()}_NARROWED"
        if field == "blocked_regions":
            for item in removed:
                if item in required_blocked:
                    return False, "AUTO_EXPAND_REQUIRED_BLOCKED_REGION_REMOVED"
            if allowed and _WILDCARD not in allowed:
                for item in removed:
                    if not _region_is_covered(item, allowed):
                        return False, "AUTO_EXPAND_REGION_OUTSIDE_POLICY"
            return True, f"{field.upper()}_AUTO_EXPANDED"
        if field == "blocked_industries":
            for item in removed:
                if item in required_blocked:
                    return False, "AUTO_EXPAND_REQUIRED_BLOCKED_INDUSTRY_REMOVED"
            if not allowed:
                return False, "AUTO_EXPAND_INDUSTRY_POLICY_EMPTY"
            if _WILDCARD not in allowed:
                for item in removed:
                    if item not in allowed:
                        return False, "AUTO_EXPAND_INDUSTRY_OUTSIDE_POLICY"
            return True, f"{field.upper()}_AUTO_EXPANDED"

    added = proposed_set - current_set
    if not added:
        return True, f"{field.upper()}_NARROWED"
    if not allowed:
        return False, f"AUTO_EXPAND_{field.upper()}_POLICY_EMPTY"
    if _WILDCARD in allowed:
        return True, f"{field.upper()}_AUTO_EXPANDED"
    for item in added:
        if field == "allowed_regions":
            if not _region_is_covered(item, allowed):
                return False, f"AUTO_EXPAND_{field.upper()}_OUTSIDE_POLICY"
        elif item not in allowed:
            return False, f"AUTO_EXPAND_{field.upper()}_OUTSIDE_POLICY"
    return True, f"{field.upper()}_AUTO_EXPANDED"


def _numeric_expansion_allowed(
    *,
    field: str,
    current: Any,
    proposed: Any,
    ceiling: Decimal | None,
) -> tuple[bool, str]:
    try:
        current_value = Decimal(str(current or 0))
        proposed_value = Decimal(str(proposed or 0))
    except (InvalidOperation, ValueError):
        return False, f"AUTO_EXPAND_{field.upper()}_INVALID"
    if proposed_value <= current_value:
        return True, f"{field.upper()}_NARROWED"
    if ceiling is None:
        return False, f"AUTO_EXPAND_{field.upper()}_NO_CEILING"
    try:
        ceiling_value = Decimal(str(ceiling))
    except (InvalidOperation, ValueError):
        return False, f"AUTO_EXPAND_{field.upper()}_INVALID_CEILING"
    if proposed_value > ceiling_value:
        return False, f"AUTO_EXPAND_{field.upper()}_EXCEEDS_CEILING"
    return True, f"{field.upper()}_AUTO_EXPANDED"


def evaluate_auto_expand(
    *,
    current: Mapping[str, Any],
    proposed: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> AutoExpandDecision:
    """Decide whether a proposed Mandate change may auto-activate.

    ``current`` and ``proposed`` are flat Mandate field maps.  ``policy`` is
    the normalized auto-expand policy from ``normalize_auto_expand_policy``.
    """
    reasons: list[str] = []
    if not policy.get("enabled"):
        reasons.append("AUTO_EXPAND_DISABLED")
    if reasons:
        return AutoExpandDecision(allowed=False, reason_codes=tuple(reasons))

    unknown = set(proposed) - (
        _EXPANDABLE_ALLOWLIST_FIELDS | _EXPANDABLE_BLOCKLIST_FIELDS | _EXPANDABLE_NUMERIC_FIELDS
    )
    if unknown:
        return AutoExpandDecision(
            allowed=False,
            reason_codes=("AUTO_EXPAND_UNSUPPORTED_FIELD",),
        )

    for field in sorted(_EXPANDABLE_ALLOWLIST_FIELDS):
        if field not in proposed:
            continue
        current_value = current.get(field) or []
        proposed_value = proposed[field] or []
        allowed = _canonical_strings(
            policy.get(
                {
                    "allowed_regions": "regions",
                    "allowed_account_types": "account_types",
                    "allowed_channels": "channels",
                    "allowed_product_ids": "product_ids",
                }[field]
            ),
            field=f"POLICY_{field.upper()}",
        )
        ok, code = _list_expansion_allowed(
            field=field,
            current=tuple(current_value),
            proposed=tuple(proposed_value),
            allowed=allowed,
        )
        if not ok:
            return AutoExpandDecision(allowed=False, reason_codes=(code,))
        reasons.append(code)

    for field in sorted(_EXPANDABLE_BLOCKLIST_FIELDS):
        if field not in proposed:
            continue
        current_value = current.get(field) or []
        proposed_value = proposed[field] or []
        if field == "blocked_regions":
            allowed = policy.get("regions", ())
            required_blocked = policy.get("required_blocked_regions", ())
        else:
            allowed = policy.get("industries", ())
            required_blocked = policy.get("required_blocked_industries", ())
        ok, code = _list_expansion_allowed(
            field=field,
            current=tuple(current_value),
            proposed=tuple(proposed_value),
            allowed=allowed,
            required_blocked=required_blocked,
        )
        if not ok:
            return AutoExpandDecision(allowed=False, reason_codes=(code,))
        reasons.append(code)

    budget = policy.get("budget", {})
    for field in sorted(_EXPANDABLE_NUMERIC_FIELDS):
        if field not in proposed:
            continue
        ceiling = budget.get(
            {
                "daily_delivery_limit": "max_daily_delivery_limit",
                "max_followups": "max_followups",
                "total_budget": "max_total_budget",
                "experiment_budget_cap": "max_experiment_budget_cap",
                "program_budget_cap": "max_program_budget_cap",
                "max_active_experiments": "max_active_experiments",
                "max_active_programs": "max_active_programs",
            }[field]
        )
        ok, code = _numeric_expansion_allowed(
            field=field,
            current=current.get(field),
            proposed=proposed[field],
            ceiling=ceiling,
        )
        if not ok:
            return AutoExpandDecision(allowed=False, reason_codes=(code,))
        reasons.append(code)

    if not reasons:
        return AutoExpandDecision(allowed=False, reason_codes=("AUTO_EXPAND_NO_CHANGE",))
    return AutoExpandDecision(allowed=True, reason_codes=tuple(reasons))


__all__ = [
    "AUTO_EXPAND_POLICY_SCHEMA_V1",
    "AutoExpandBlocked",
    "AutoExpandDecision",
    "evaluate_auto_expand",
    "normalize_auto_expand_policy",
]

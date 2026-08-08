"""Canonical documents for the isolated pre-Mandate LIVE readiness ledger."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def build_live_readiness_scope_document(
    *,
    requested_product_ids: Sequence[str],
    allowed_regions: Sequence[str],
) -> dict[str, Any]:
    return {
        "schema": "live-readiness-scope-v1",
        "purpose": "PRODUCT_READINESS_ONLY",
        "authorization_effect": "NONE",
        "eligible_for_live_study": False,
        "requested_product_ids": list(requested_product_ids),
        "allowed_regions": list(allowed_regions),
        "provider_access_allowed": False,
        "customer_side_effects_allowed": False,
        "source_fetch_allowed": False,
        "delivery_limit": 0,
        "budget_limit": "0.0000",
    }


def build_live_portfolio_snapshot_document(
    *,
    readiness_run_id: str,
    organization_id: str,
    catalog_organization_link_id: str,
    catalog_cursor: str,
    completed_event_cursor: int,
    observed_high_water_cursor: int,
    scope_hash: str,
    reservation_hash: str,
    evaluated_at: str,
    product_index: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema": "live-portfolio-snapshot-v1",
        "readiness_run_id": readiness_run_id,
        "organization_id": organization_id,
        "catalog_organization_link_id": catalog_organization_link_id,
        "catalog_cursor": catalog_cursor,
        "completed_event_cursor": completed_event_cursor,
        "observed_high_water_cursor": observed_high_water_cursor,
        "scope_hash": scope_hash,
        "reservation_hash": reservation_hash,
        "rule_bundle": "STRICT_V2",
        "evaluated_at": evaluated_at,
        "product_index": product_index,
        "authorization_effect": "NONE",
        "eligible_for_live_study": False,
    }


def build_live_gate_document(
    *,
    run_id: str,
    portfolio_snapshot_hash: str,
    scope_hash: str,
    catalog_product_id: str,
    catalog_snapshot_id: str,
    catalog_snapshot_version: int,
    index_content_hash: str,
    product_snapshot_hash: str | None,
    assessment_version: int,
    ordinal: int,
    stage: str,
    gate_code: str,
    outcome: str,
    reason_codes: Sequence[str],
    evaluated_at: str,
) -> dict[str, Any]:
    return {
        "schema": "live-readiness-gate-v1",
        "run_id": run_id,
        "portfolio_snapshot_hash": portfolio_snapshot_hash,
        "scope_hash": scope_hash,
        "catalog_product_id": catalog_product_id,
        "catalog_snapshot_id": catalog_snapshot_id,
        "catalog_snapshot_version": catalog_snapshot_version,
        "index_content_hash": index_content_hash,
        "product_snapshot_hash": product_snapshot_hash,
        "assessment_version": assessment_version,
        "ordinal": ordinal,
        "stage": stage,
        "gate_code": gate_code,
        "outcome": outcome,
        "reason_codes": list(reason_codes),
        "rule_bundle": "STRICT_V2",
        "evaluated_at": evaluated_at,
        "authorization_effect": "NONE",
    }


def build_live_assessment_document(
    *,
    run_id: str,
    portfolio_snapshot_hash: str,
    scope_hash: str,
    catalog_product_id: str,
    catalog_snapshot_id: str,
    catalog_snapshot_version: int,
    index_content_hash: str,
    product_snapshot_hash: str | None,
    assessment_version: int,
    gate_hashes: Sequence[str],
    status: str,
    reason_codes: Sequence[str],
    evaluated_at: str,
) -> dict[str, Any]:
    return {
        "schema": "live-readiness-assessment-v1",
        "assessment_kind": "PRE_MANDATE",
        "run_id": run_id,
        "portfolio_snapshot_hash": portfolio_snapshot_hash,
        "scope_hash": scope_hash,
        "catalog_product_id": catalog_product_id,
        "catalog_snapshot_id": catalog_snapshot_id,
        "catalog_snapshot_version": catalog_snapshot_version,
        "index_content_hash": index_content_hash,
        "product_snapshot_hash": product_snapshot_hash,
        "assessment_version": assessment_version,
        "gate_hashes": list(gate_hashes),
        "status": status,
        "reason_codes": list(reason_codes),
        "rule_bundle": "STRICT_V2",
        "evaluated_at": evaluated_at,
        "authorization_effect": "NONE",
        "eligible_for_live_study": False,
    }

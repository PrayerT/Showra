"""Build the frozen SINTERA Slice 2 portfolio scenario through the Catalog API."""

from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass
from typing import Any

from .contracts import (
    CatalogPortfolioProductV1,
    EpistemicType,
    canonical_sha256,
)
from .gateway import (
    CatalogPortfolioGateway,
    CatalogPortfolioScan,
    fetch_verified_product_snapshot,
    scan_catalog_portfolio,
)
from .readiness import (
    PromotionReadinessStatus,
    ReadinessContext,
    evaluate_full_readiness,
    evaluate_index_readiness,
)
from .simulation import (
    FrozenScenarioCatalogBundleV1,
    SimulationOverrideBundleV1,
    SimulationPortfolioManifestV1,
    SimulationProductOverrideV1,
    materialize_effective_product_snapshot,
    override_bundle_hash,
    validate_frozen_catalog_bundle,
    validate_sintera_scenario_portfolio,
)

SINTERA_SLICE2_SCENARIO_ID = "d932182d-a5ac-52a8-a159-ec71ef12312c"
SINTERA_SLICE2_SCENARIO_VERSION = 1
SINTERA_SLICE2_SEED = 20260806
SINTERA_SLICE2_CAPTURED_AT = "2026-08-06T00:00:00.000000Z"
SINTERA_MODEL_PATTERN = re.compile(r"^PM-BATCH-(G|B|P)-(\d{2})$")
OVERRIDE_MODELS = frozenset(
    {
        "PM-BATCH-G-01",
        "PM-BATCH-G-02",
        "PM-BATCH-G-03",
        "PM-BATCH-G-04",
        "PM-BATCH-B-01",
        "PM-BATCH-B-02",
        "PM-BATCH-B-03",
        "PM-BATCH-B-04",
        "PM-BATCH-P-01",
        "PM-BATCH-P-02",
        "PM-BATCH-P-03",
        "PM-BATCH-P-04",
    }
)
REVIEW_MODELS = frozenset(
    {
        "PM-BATCH-G-03",
        "PM-BATCH-G-04",
        "PM-BATCH-B-03",
        "PM-BATCH-B-04",
        "PM-BATCH-P-03",
        "PM-BATCH-P-04",
    }
)


@dataclass(frozen=True, slots=True)
class SinteraSlice2Fixture:
    manifest: SimulationPortfolioManifestV1
    override_bundle: SimulationOverrideBundleV1
    catalog_bundle: FrozenScenarioCatalogBundleV1
    oracle: dict[str, Any]


def _model_sort_key(product: CatalogPortfolioProductV1) -> tuple[int, int]:
    match = SINTERA_MODEL_PATTERN.fullmatch(product.model_number or "")
    if match is None:
        raise ValueError(f"unexpected SINTERA Slice 2 model number: {product.model_number!r}")
    group, raw_number = match.groups()
    return {"G": 0, "B": 1, "P": 2}[group], int(raw_number)


def select_sintera_slice2_products(
    scan: CatalogPortfolioScan,
) -> tuple[CatalogPortfolioProductV1, ...]:
    products = tuple(
        sorted(
            (
                product
                for product in scan.products
                if SINTERA_MODEL_PATTERN.fullmatch(product.model_number or "")
            ),
            key=_model_sort_key,
        )
    )
    if len(products) != 50:
        raise ValueError(
            f"SINTERA Slice 2 requires exactly 50 PM-BATCH products; found {len(products)}"
        )
    expected_models = {
        *(f"PM-BATCH-G-{index:02d}" for index in range(1, 16)),
        *(f"PM-BATCH-B-{index:02d}" for index in range(1, 21)),
        *(f"PM-BATCH-P-{index:02d}" for index in range(1, 16)),
    }
    actual_models = {product.model_number for product in products}
    if actual_models != expected_models:
        raise ValueError("SINTERA Slice 2 model-number set is incomplete or contains extras")
    return products


def _product_scenario_values(model_number: str) -> tuple[str, str, str]:
    group = SINTERA_MODEL_PATTERN.fullmatch(model_number).group(1)  # type: ignore[union-attr]
    return {
        "G": (
            "无刷电钻传动",
            "电动工具 OEM",
            "图纸评审、DFM 与小批量打样",
        ),
        "B": (
            "工业设备滑动支承",
            "工业设备 OEM",
            "规格验证、材料边界确认与小批量打样",
        ),
        "P": (
            "液压泵转子组件",
            "液压设备 OEM",
            "关键尺寸确认、性能边界验证与小批量打样",
        ),
    }[group]


def _simulation_override(product: CatalogPortfolioProductV1) -> SimulationProductOverrideV1:
    assert product.model_number is not None
    application, account_type, value_proposition = _product_scenario_values(product.model_number)
    namespace = uuid.UUID(SINTERA_SLICE2_SCENARIO_ID)
    override_id = str(uuid.uuid5(namespace, f"override:{product.product_id}"))
    evidence_id = str(uuid.uuid5(namespace, f"evidence:{product.product_id}"))
    evidence_document = {
        "evidence_id": evidence_id,
        "evidence_type": "SIMULATED_USER_DECLARATION",
        "source_ref": f"scenario://sintera-pm-slice2-v1/{product.model_number}",
        "statement": (
            "DRY_RUN 场景假定供应商已确认该产品可在江苏区域面向"
            f"{account_type}提供{value_proposition}；该声明不得进入 LIVE。"
        ),
    }
    evidence_document["content_hash"] = canonical_sha256(evidence_document)
    technical_constraints: list[dict[str, Any]] = []
    reason_codes = ["FIXED_SLICE2_READY_BRANCH"]
    if product.model_number in REVIEW_MODELS:
        technical_constraints.append(
            {
                "key": "critical_dimension_tolerance",
                "value": None,
                "unit": "mm",
                "epistemic_type": EpistemicType.UNKNOWN,
                "evidence_ids": [],
            }
        )
        reason_codes = ["FIXED_SLICE2_REVIEW_BRANCH"]
    payload: dict[str, Any] = {
        "contract_version": "1.0",
        "override_id": override_id,
        "scenario_id": SINTERA_SLICE2_SCENARIO_ID,
        "version": 1,
        "catalog_product_id": product.product_id,
        "base_catalog_snapshot_id": product.snapshot_id,
        "base_catalog_snapshot_version": product.snapshot_version,
        "base_content_hash": product.content_hash,
        "approved_claims": [
            {
                "claim_id": f"simulation-{product.model_number.lower()}-sample-support-v1",
                "key": "sample_and_engineering_support",
                "text": f"可提供{value_proposition}。",
                "evidence_ids": [evidence_id],
                "approval_scope": "OUTBOUND",
            }
        ],
        "applications": [
            {
                "key": "application_scenario",
                "value": application,
                "unit": None,
                "epistemic_type": EpistemicType.SUPPORTED_INFERENCE,
                "evidence_ids": [evidence_id],
            }
        ],
        "technical_constraints": technical_constraints,
        "commercial_constraints": {
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "constraints_known": True,
        },
        "capacity_snapshot": {"status": "AVAILABLE", "scope": "SMALL_BATCH_DRY_RUN"},
        "certification_snapshot": {
            "scope_known": True,
            "external_claim_allowed": False,
            "certifications": [],
        },
        "cta_capabilities": ["DRAWING_UPLOAD", "SAMPLE_REQUEST"],
        "evidence": [evidence_document],
        "reason_codes": reason_codes,
        "source_refs": ["scenario://sintera-pm-slice2-v1/mandate-assumptions"],
    }
    payload["content_hash"] = canonical_sha256(payload)
    return SimulationProductOverrideV1.model_validate(payload)


async def freeze_sintera_slice2_fixture(
    gateway: CatalogPortfolioGateway,
    *,
    catalog_organization_id: str,
    page_size: int = 50,
) -> SinteraSlice2Fixture:
    scan = await scan_catalog_portfolio(
        gateway,
        catalog_organization_id=catalog_organization_id,
        page_size=page_size,
    )
    products = select_sintera_slice2_products(scan)
    overrides = tuple(
        sorted(
            (
                _simulation_override(product)
                for product in products
                if product.model_number in OVERRIDE_MODELS
            ),
            key=lambda item: item.override_id,
        )
    )
    override_bundle = SimulationOverrideBundleV1(
        contract_version="1.0",
        scenario_id=SINTERA_SLICE2_SCENARIO_ID,
        overrides=overrides,
    )
    overrides_by_product = {item.catalog_product_id: item for item in overrides}
    manifest_payload: dict[str, Any] = {
        "contract_version": "1.0",
        "scenario_id": SINTERA_SLICE2_SCENARIO_ID,
        "scenario_version": SINTERA_SLICE2_SCENARIO_VERSION,
        "catalog_organization_id": catalog_organization_id,
        "catalog_portfolio_cursor": scan.portfolio_cursor,
        "seed": SINTERA_SLICE2_SEED,
        "product_count": len(products),
        "products": [
            {
                "ordinal": ordinal,
                "catalog_product_id": product.product_id,
                "catalog_snapshot_id": product.snapshot_id,
                "catalog_snapshot_version": product.snapshot_version,
                "index_content_hash": product.content_hash,
                "simulation_override_ref": (
                    overrides_by_product[product.product_id].override_id
                    if product.product_id in overrides_by_product
                    else None
                ),
            }
            for ordinal, product in enumerate(products, start=1)
        ],
        "override_bundle_hash": override_bundle_hash(override_bundle),
        "generated_at": SINTERA_SLICE2_CAPTURED_AT,
    }
    manifest_payload["content_hash"] = canonical_sha256(manifest_payload)
    manifest = SimulationPortfolioManifestV1.model_validate(manifest_payload)
    validated = validate_sintera_scenario_portfolio(manifest, overrides)

    detail_products = tuple(
        product for product in products if product.product_id in overrides_by_product
    )
    detail_snapshots = await asyncio.gather(
        *(
            fetch_verified_product_snapshot(
                gateway,
                catalog_organization_id=catalog_organization_id,
                snapshot_id=product.snapshot_id,
                expected_content_hash=product.content_hash,
                expected_product_id=product.product_id,
            )
            for product in detail_products
        )
    )
    catalog_payload: dict[str, Any] = {
        "contract_version": "1.0",
        "scenario_id": SINTERA_SLICE2_SCENARIO_ID,
        "catalog_organization_id": catalog_organization_id,
        "catalog_portfolio_cursor": scan.portfolio_cursor,
        "captured_at": SINTERA_SLICE2_CAPTURED_AT,
        "product_count": len(products),
        "products": [
            {"ordinal": ordinal, "index": product.model_dump(mode="json")}
            for ordinal, product in enumerate(products, start=1)
        ],
        "product_snapshots": [snapshot.model_dump(mode="json") for snapshot in detail_snapshots],
    }
    catalog_payload["content_hash"] = canonical_sha256(catalog_payload)
    catalog_bundle = validate_frozen_catalog_bundle(
        catalog_payload,
        expected_manifest=validated.manifest,
    )

    statuses: dict[str, list[str]] = {
        PromotionReadinessStatus.READY: [],
        PromotionReadinessStatus.REVIEW_REQUIRED: [],
        PromotionReadinessStatus.NOT_READY: [],
    }
    details_by_id = {item.snapshot_id: item for item in catalog_bundle.product_snapshots}
    overrides_by_id = validated.overrides_by_id
    for product, manifest_item in zip(products, validated.manifest.products, strict=True):
        context = ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            has_simulation_override=manifest_item.simulation_override_ref is not None,
        )
        index_decision = evaluate_index_readiness(product, context=context)
        if index_decision.status is not None:
            status = index_decision.status
        else:
            effective = materialize_effective_product_snapshot(
                details_by_id[manifest_item.catalog_snapshot_id],
                manifest_item=manifest_item,
                override=(
                    overrides_by_id[manifest_item.simulation_override_ref]
                    if manifest_item.simulation_override_ref is not None
                    else None
                ),
            )
            status = evaluate_full_readiness(effective.snapshot, context=context).status
        assert status is not None
        statuses[status].append(product.model_number or "")
    actual_counts = {key: len(value) for key, value in statuses.items()}
    expected_counts = {
        PromotionReadinessStatus.READY: 6,
        PromotionReadinessStatus.REVIEW_REQUIRED: 6,
        PromotionReadinessStatus.NOT_READY: 38,
    }
    if actual_counts != expected_counts:
        raise ValueError(f"SINTERA Slice 2 readiness oracle drifted: {actual_counts!r}")
    oracle_payload: dict[str, Any] = {
        "schema_version": "showra.growth.sintera-slice2-oracle.v1",
        "scenario_id": SINTERA_SLICE2_SCENARIO_ID,
        "catalog_portfolio_cursor": scan.portfolio_cursor,
        "product_count": 50,
        "detail_load_count": len(detail_snapshots),
        "ready_model_numbers": statuses[PromotionReadinessStatus.READY],
        "review_required_model_numbers": statuses[PromotionReadinessStatus.REVIEW_REQUIRED],
        "not_ready_model_numbers": statuses[PromotionReadinessStatus.NOT_READY],
        "expected_selected_model_number": "PM-BATCH-G-01",
        "negative_fixture_ref": "iron-powder-to-power-tool-oem.v1.json",
    }
    oracle_payload["content_hash"] = canonical_sha256(oracle_payload)
    return SinteraSlice2Fixture(
        manifest=manifest,
        override_bundle=override_bundle,
        catalog_bundle=catalog_bundle,
        oracle=oracle_payload,
    )

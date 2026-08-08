"""Deterministically rebase the frozen SINTERA fixture for isolated tenants.

The Slice 2 fixture is content addressed and its UUIDs model globally scoped
Catalog and simulation identities.  Reusing the fixture bytes for multiple
organizations would therefore alias primary keys.  This module derives a new,
fully validated fixture from a trusted base without changing its product mix or
readiness oracle.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .contracts import (
    CatalogProductSnapshotV1,
    canonical_sha256,
    recompute_product_snapshot_content_hash,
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

_VARIANT_NAMESPACE = uuid.uuid5(
    uuid.NAMESPACE_URL,
    "https://showra.com/growth/sintera-fixture-variant/v1",
)
_TENANT_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
_FIXTURE_FILENAMES = {
    "manifest": "portfolio-manifest.v1.json",
    "overrides": "simulation-overrides.v1.json",
    "catalog": "catalog-fixture.v1.json",
    "oracle": "readiness-oracle.v1.json",
}
_ORACLE_KEYS = {
    "schema_version",
    "scenario_id",
    "catalog_portfolio_cursor",
    "product_count",
    "detail_load_count",
    "ready_model_numbers",
    "review_required_model_numbers",
    "not_ready_model_numbers",
    "expected_selected_model_number",
    "negative_fixture_ref",
    "content_hash",
}
_EXPECTED_READINESS_COUNTS = {
    PromotionReadinessStatus.READY: 6,
    PromotionReadinessStatus.REVIEW_REQUIRED: 6,
    PromotionReadinessStatus.NOT_READY: 38,
}


class SinteraFixtureVariantError(ValueError):
    """A fixture cannot be rebased or written without weakening integrity."""


class FixtureDocumentSet(Protocol):
    fixture_dir: Path
    manifest: SimulationPortfolioManifestV1
    overrides: SimulationOverrideBundleV1
    catalog: FrozenScenarioCatalogBundleV1
    oracle: dict[str, Any]


@dataclass(frozen=True, slots=True)
class SinteraFixtureDocuments:
    """The four documents consumed by ``load_sintera_slice2_fixture``."""

    fixture_dir: Path
    manifest: SimulationPortfolioManifestV1
    overrides: SimulationOverrideBundleV1
    catalog: FrozenScenarioCatalogBundleV1
    oracle: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _IdentityMap:
    catalog_organization_id: str
    scenario_id: str
    product_ids: Mapping[str, str]
    snapshot_ids: Mapping[str, str]
    override_ids: Mapping[str, str]
    catalog_evidence_ids: Mapping[str, str]
    simulation_evidence_ids: Mapping[str, str]


def _declared_content_hash(document: Mapping[str, Any]) -> str:
    payload = dict(document)
    payload.pop("content_hash", None)
    return canonical_sha256(payload)


def _derived_uuid(namespace: uuid.UUID, kind: str, source_id: str) -> str:
    return str(uuid.uuid5(namespace, f"{kind}:{source_id}"))


def _validated_tenant_namespace(tenant_key: str) -> uuid.UUID:
    if not isinstance(tenant_key, str) or _TENANT_KEY_PATTERN.fullmatch(tenant_key) is None:
        raise SinteraFixtureVariantError("tenant_key must match ^[a-z0-9][a-z0-9._-]{0,127}$")
    return uuid.uuid5(_VARIANT_NAMESPACE, tenant_key)


def _catalog_evidence_ids(snapshot: CatalogProductSnapshotV1) -> set[str]:
    declared = {item.evidence_id for item in snapshot.evidence_refs}
    referenced: set[str] = set()
    for fact in (
        *snapshot.facts,
        *snapshot.applications,
        *snapshot.technical_constraints,
    ):
        referenced.update(fact.evidence_ids)
    for claim in snapshot.approved_claims:
        referenced.update(claim.evidence_ids)
    if not referenced.issubset(declared):
        raise SinteraFixtureVariantError(
            "Catalog snapshot facts or claims reference undeclared evidence"
        )
    return declared


def _replace_evidence_references(
    document: dict[str, Any],
    evidence_ids: Mapping[str, str],
) -> None:
    for field_name in (
        "facts",
        "approved_claims",
        "applications",
        "technical_constraints",
    ):
        for statement in document.get(field_name) or []:
            statement["evidence_ids"] = [
                evidence_ids[evidence_id] for evidence_id in statement["evidence_ids"]
            ]


def _validate_oracle(
    oracle: Mapping[str, Any],
    *,
    manifest: SimulationPortfolioManifestV1,
    catalog: FrozenScenarioCatalogBundleV1,
) -> dict[str, Any]:
    document = copy.deepcopy(dict(oracle))
    if set(document) != _ORACLE_KEYS:
        raise SinteraFixtureVariantError("readiness oracle fields drifted")
    if _declared_content_hash(document) != document["content_hash"]:
        raise SinteraFixtureVariantError("readiness oracle content_hash mismatch")
    if (
        document["schema_version"] != "showra.growth.sintera-slice2-oracle.v1"
        or document["scenario_id"] != manifest.scenario_id
        or document["catalog_portfolio_cursor"] != manifest.catalog_portfolio_cursor
        or document["product_count"] != manifest.product_count
        or document["detail_load_count"] != len(catalog.product_snapshots)
    ):
        raise SinteraFixtureVariantError("readiness oracle scope mismatch")
    if document["product_count"] != 50 or document["detail_load_count"] != 12:
        raise SinteraFixtureVariantError("SINTERA fixture must preserve 50 products and 12 details")

    model_numbers = [item.index.model_number for item in catalog.products]
    if any(model_number is None for model_number in model_numbers):
        raise SinteraFixtureVariantError("SINTERA fixture products require model numbers")
    status_lists = {
        PromotionReadinessStatus.READY: document["ready_model_numbers"],
        PromotionReadinessStatus.REVIEW_REQUIRED: document["review_required_model_numbers"],
        PromotionReadinessStatus.NOT_READY: document["not_ready_model_numbers"],
    }
    if {status: len(values) for status, values in status_lists.items()} != (
        _EXPECTED_READINESS_COUNTS
    ):
        raise SinteraFixtureVariantError("readiness oracle must preserve the 6/6/38 split")
    flattened = [value for values in status_lists.values() for value in values]
    if len(flattened) != len(set(flattened)) or set(flattened) != set(model_numbers):
        raise SinteraFixtureVariantError(
            "readiness oracle must classify each frozen product exactly once"
        )
    if (
        document["expected_selected_model_number"]
        not in status_lists[PromotionReadinessStatus.READY]
    ):
        raise SinteraFixtureVariantError("oracle selection must be a READY product")
    return document


def _classify_readiness(
    *,
    manifest: SimulationPortfolioManifestV1,
    overrides: SimulationOverrideBundleV1,
    catalog: FrozenScenarioCatalogBundleV1,
) -> dict[str, list[str]]:
    validated = validate_sintera_scenario_portfolio(manifest, overrides.overrides)
    details = {item.snapshot_id: item for item in catalog.product_snapshots}
    statuses: dict[str, list[str]] = {
        PromotionReadinessStatus.READY: [],
        PromotionReadinessStatus.REVIEW_REQUIRED: [],
        PromotionReadinessStatus.NOT_READY: [],
    }
    for frozen, manifest_item in zip(catalog.products, manifest.products, strict=True):
        context = ReadinessContext(
            allowed_regions=frozenset({"CN-JS"}),
            has_simulation_override=manifest_item.simulation_override_ref is not None,
        )
        index_decision = evaluate_index_readiness(frozen.index, context=context)
        if index_decision.status is not None:
            status = index_decision.status
        else:
            try:
                snapshot = details[manifest_item.catalog_snapshot_id]
                override = validated.overrides_by_id[manifest_item.simulation_override_ref]  # type: ignore[index]
            except KeyError as exc:
                raise SinteraFixtureVariantError(
                    "candidate product is missing its detail or simulation override"
                ) from exc
            effective = materialize_effective_product_snapshot(
                snapshot,
                manifest_item=manifest_item,
                override=override,
            )
            status = evaluate_full_readiness(effective.snapshot, context=context).status
        if status is None or frozen.index.model_number is None:
            raise SinteraFixtureVariantError("readiness evaluation did not produce a status")
        statuses[status].append(frozen.index.model_number)
    return statuses


def _validate_fixture(fixture: FixtureDocumentSet) -> SinteraFixtureDocuments:
    try:
        manifest = SimulationPortfolioManifestV1.model_validate(
            fixture.manifest.model_dump(mode="json")
        )
        overrides = SimulationOverrideBundleV1.model_validate(
            fixture.overrides.model_dump(mode="json")
        )
        validated = validate_sintera_scenario_portfolio(manifest, overrides.overrides)
        catalog = validate_frozen_catalog_bundle(
            fixture.catalog.model_dump(mode="json"),
            expected_manifest=validated.manifest,
        )
        for snapshot in catalog.product_snapshots:
            _catalog_evidence_ids(snapshot)
        oracle = _validate_oracle(
            fixture.oracle,
            manifest=validated.manifest,
            catalog=catalog,
        )
        actual = _classify_readiness(
            manifest=validated.manifest,
            overrides=overrides,
            catalog=catalog,
        )
        expected = {
            PromotionReadinessStatus.READY: oracle["ready_model_numbers"],
            PromotionReadinessStatus.REVIEW_REQUIRED: oracle["review_required_model_numbers"],
            PromotionReadinessStatus.NOT_READY: oracle["not_ready_model_numbers"],
        }
        if actual != expected:
            raise SinteraFixtureVariantError(
                "computed readiness does not match the frozen 6/6/38 oracle"
            )
    except SinteraFixtureVariantError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise SinteraFixtureVariantError(f"fixture validation failed: {exc}") from exc
    return SinteraFixtureDocuments(
        fixture_dir=Path(fixture.fixture_dir),
        manifest=validated.manifest,
        overrides=overrides,
        catalog=catalog,
        oracle=oracle,
    )


def _build_identity_map(
    base: SinteraFixtureDocuments,
    *,
    tenant_namespace: uuid.UUID,
) -> _IdentityMap:
    manifest = base.manifest
    product_ids = {
        item.catalog_product_id: _derived_uuid(
            tenant_namespace,
            "catalog-product",
            item.catalog_product_id,
        )
        for item in manifest.products
    }
    snapshot_ids = {
        item.catalog_snapshot_id: _derived_uuid(
            tenant_namespace,
            "catalog-snapshot",
            item.catalog_snapshot_id,
        )
        for item in manifest.products
    }
    override_ids = {
        item.override_id: _derived_uuid(
            tenant_namespace,
            "simulation-override",
            item.override_id,
        )
        for item in base.overrides.overrides
    }

    catalog_evidence_hashes: dict[str, str] = {}
    for snapshot in base.catalog.product_snapshots:
        for evidence in snapshot.evidence_refs:
            existing_hash = catalog_evidence_hashes.setdefault(
                evidence.evidence_id,
                evidence.content_hash,
            )
            if existing_hash != evidence.content_hash:
                raise SinteraFixtureVariantError(
                    "Catalog evidence ID is associated with multiple content hashes"
                )
    catalog_evidence_ids = {
        evidence_id: _derived_uuid(tenant_namespace, "catalog-evidence", evidence_id)
        for evidence_id in catalog_evidence_hashes
    }

    simulation_evidence = [
        evidence.evidence_id
        for override in base.overrides.overrides
        for evidence in override.evidence
    ]
    if len(simulation_evidence) != len(set(simulation_evidence)):
        raise SinteraFixtureVariantError("simulation evidence IDs must be globally unique")
    simulation_evidence_ids = {
        evidence_id: _derived_uuid(tenant_namespace, "simulation-evidence", evidence_id)
        for evidence_id in simulation_evidence
    }

    identities = _IdentityMap(
        catalog_organization_id=_derived_uuid(
            tenant_namespace,
            "catalog-organization",
            manifest.catalog_organization_id,
        ),
        scenario_id=_derived_uuid(
            tenant_namespace,
            "simulation-scenario",
            manifest.scenario_id,
        ),
        product_ids=product_ids,
        snapshot_ids=snapshot_ids,
        override_ids=override_ids,
        catalog_evidence_ids=catalog_evidence_ids,
        simulation_evidence_ids=simulation_evidence_ids,
    )
    all_generated_ids = [
        identities.catalog_organization_id,
        identities.scenario_id,
        *identities.product_ids.values(),
        *identities.snapshot_ids.values(),
        *identities.override_ids.values(),
        *identities.catalog_evidence_ids.values(),
        *identities.simulation_evidence_ids.values(),
    ]
    if len(all_generated_ids) != len(set(all_generated_ids)):
        raise SinteraFixtureVariantError("generated fixture identities collided")
    return identities


def _rebase_catalog_snapshot(
    snapshot: CatalogProductSnapshotV1,
    *,
    identities: _IdentityMap,
) -> CatalogProductSnapshotV1:
    document = snapshot.model_dump(mode="json")
    document["catalog_organization_id"] = identities.catalog_organization_id
    document["catalog_product_id"] = identities.product_ids[snapshot.catalog_product_id]
    document["snapshot_id"] = identities.snapshot_ids[snapshot.snapshot_id]
    _replace_evidence_references(document, identities.catalog_evidence_ids)
    document["evidence_refs"] = [
        {
            "evidence_id": identities.catalog_evidence_ids[item.evidence_id],
            "content_hash": canonical_sha256(
                {
                    "schema_version": "showra.growth.rebased-catalog-evidence-ref.v1",
                    "base_content_hash": item.content_hash,
                    "evidence_id": identities.catalog_evidence_ids[item.evidence_id],
                }
            ),
        }
        for item in snapshot.evidence_refs
    ]
    document["content_hash"] = recompute_product_snapshot_content_hash(document)
    return CatalogProductSnapshotV1.model_validate(document)


def _rebase_index_hash(
    base_index: Mapping[str, Any],
    rebased_index_without_hash: Mapping[str, Any],
) -> str:
    return canonical_sha256(
        {
            "schema_version": "showra.growth.rebased-catalog-index-declaration.v1",
            "base_catalog_snapshot_hash": base_index["content_hash"],
            "rebased_index": dict(rebased_index_without_hash),
        }
    )


def _rebase_override(
    override: SimulationProductOverrideV1,
    *,
    identities: _IdentityMap,
    index_hashes: Mapping[str, str],
) -> SimulationProductOverrideV1:
    document = override.model_dump(mode="json")
    document["override_id"] = identities.override_ids[override.override_id]
    document["scenario_id"] = identities.scenario_id
    document["catalog_product_id"] = identities.product_ids[override.catalog_product_id]
    document["base_catalog_snapshot_id"] = identities.snapshot_ids[
        override.base_catalog_snapshot_id
    ]
    document["base_content_hash"] = index_hashes[override.catalog_product_id]
    _replace_evidence_references(document, identities.simulation_evidence_ids)
    document["evidence"] = []
    for evidence in override.evidence:
        evidence_document = evidence.model_dump(mode="json")
        evidence_document["evidence_id"] = identities.simulation_evidence_ids[evidence.evidence_id]
        evidence_document["content_hash"] = _declared_content_hash(evidence_document)
        document["evidence"].append(evidence_document)
    document["content_hash"] = _declared_content_hash(document)
    return SimulationProductOverrideV1.model_validate(document)


def _portfolio_cursor(
    *,
    base_cursor: str,
    catalog_organization_id: str,
    products: list[dict[str, Any]],
) -> str:
    return canonical_sha256(
        {
            "schema_version": "showra.growth.rebased-catalog-portfolio-cursor.v1",
            "base_catalog_portfolio_cursor": base_cursor,
            "catalog_organization_id": catalog_organization_id,
            "products": [
                {
                    "ordinal": item["ordinal"],
                    "catalog_product_id": item["index"]["product_id"],
                    "catalog_snapshot_id": item["index"]["snapshot_id"],
                    "catalog_snapshot_version": item["index"]["snapshot_version"],
                    "sequence": item["index"]["sequence"],
                    "index_content_hash": item["index"]["content_hash"],
                }
                for item in products
            ],
        }
    )


def rebase_sintera_slice2_fixture(
    base: FixtureDocumentSet,
    tenant_key: str,
) -> SinteraFixtureDocuments:
    """Return a validated, tenant-isolated variant of the frozen 50-product fixture."""

    tenant_namespace = _validated_tenant_namespace(tenant_key)
    validated_base = _validate_fixture(base)
    identities = _build_identity_map(validated_base, tenant_namespace=tenant_namespace)

    rebased_snapshots = tuple(
        _rebase_catalog_snapshot(snapshot, identities=identities)
        for snapshot in validated_base.catalog.product_snapshots
    )
    snapshot_hashes = {
        snapshot.snapshot_id: snapshot.content_hash for snapshot in rebased_snapshots
    }

    rebased_products: list[dict[str, Any]] = []
    index_hashes: dict[str, str] = {}
    for frozen in validated_base.catalog.products:
        base_index = frozen.index.model_dump(mode="json")
        index_document = dict(base_index)
        index_document["product_id"] = identities.product_ids[frozen.index.product_id]
        index_document["snapshot_id"] = identities.snapshot_ids[frozen.index.snapshot_id]
        index_document.pop("content_hash")
        content_hash = snapshot_hashes.get(index_document["snapshot_id"])
        if content_hash is None:
            content_hash = _rebase_index_hash(base_index, index_document)
        index_document["content_hash"] = content_hash
        index_hashes[frozen.index.product_id] = content_hash
        rebased_products.append({"ordinal": frozen.ordinal, "index": index_document})

    portfolio_cursor = _portfolio_cursor(
        base_cursor=validated_base.manifest.catalog_portfolio_cursor,
        catalog_organization_id=identities.catalog_organization_id,
        products=rebased_products,
    )
    rebased_overrides = tuple(
        sorted(
            (
                _rebase_override(
                    override,
                    identities=identities,
                    index_hashes=index_hashes,
                )
                for override in validated_base.overrides.overrides
            ),
            key=lambda item: item.override_id,
        )
    )
    override_bundle = SimulationOverrideBundleV1(
        contract_version="1.0",
        scenario_id=identities.scenario_id,
        overrides=rebased_overrides,
    )

    manifest_document = validated_base.manifest.model_dump(mode="json")
    manifest_document["scenario_id"] = identities.scenario_id
    manifest_document["catalog_organization_id"] = identities.catalog_organization_id
    manifest_document["catalog_portfolio_cursor"] = portfolio_cursor
    manifest_document["products"] = [
        {
            "ordinal": item.ordinal,
            "catalog_product_id": identities.product_ids[item.catalog_product_id],
            "catalog_snapshot_id": identities.snapshot_ids[item.catalog_snapshot_id],
            "catalog_snapshot_version": item.catalog_snapshot_version,
            "index_content_hash": index_hashes[item.catalog_product_id],
            "simulation_override_ref": (
                identities.override_ids[item.simulation_override_ref]
                if item.simulation_override_ref is not None
                else None
            ),
        }
        for item in validated_base.manifest.products
    ]
    manifest_document["override_bundle_hash"] = override_bundle_hash(override_bundle)
    manifest_document["content_hash"] = _declared_content_hash(manifest_document)
    manifest = SimulationPortfolioManifestV1.model_validate(manifest_document)

    catalog_document = validated_base.catalog.model_dump(mode="json")
    catalog_document["scenario_id"] = identities.scenario_id
    catalog_document["catalog_organization_id"] = identities.catalog_organization_id
    catalog_document["catalog_portfolio_cursor"] = portfolio_cursor
    catalog_document["products"] = rebased_products
    catalog_document["product_snapshots"] = [
        snapshot.model_dump(mode="json") for snapshot in rebased_snapshots
    ]
    catalog_document["content_hash"] = _declared_content_hash(catalog_document)
    catalog = validate_frozen_catalog_bundle(
        catalog_document,
        expected_manifest=manifest,
    )

    oracle = copy.deepcopy(validated_base.oracle)
    oracle["scenario_id"] = identities.scenario_id
    oracle["catalog_portfolio_cursor"] = portfolio_cursor
    oracle["content_hash"] = _declared_content_hash(oracle)
    result = SinteraFixtureDocuments(
        fixture_dir=validated_base.fixture_dir,
        manifest=manifest,
        overrides=override_bundle,
        catalog=catalog,
        oracle=oracle,
    )
    return _validate_fixture(result)


def _serialized_fixture_documents(fixture: FixtureDocumentSet) -> dict[str, bytes]:
    validated = _validate_fixture(fixture)
    documents = {
        "manifest": validated.manifest.model_dump(mode="json"),
        "overrides": validated.overrides.model_dump(mode="json"),
        "catalog": validated.catalog.model_dump(mode="json"),
        "oracle": validated.oracle,
    }
    return {
        key: (
            json.dumps(
                document,
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
                allow_nan=False,
            )
            + "\n"
        ).encode("utf-8")
        for key, document in documents.items()
    }


def write_sintera_slice2_fixture(
    fixture: FixtureDocumentSet,
    output_dir: Path,
) -> dict[str, Path]:
    """Write loader-compatible bytes, refusing to replace conflicting output."""

    payloads = _serialized_fixture_documents(fixture)
    root = output_dir.expanduser().resolve()
    paths = {key: root / filename for key, filename in _FIXTURE_FILENAMES.items()}
    if root.exists() and not root.is_dir():
        raise SinteraFixtureVariantError(f"fixture output is not a directory: {root}")
    try:
        for key, path in paths.items():
            if path.exists() and path.read_bytes() != payloads[key]:
                raise SinteraFixtureVariantError(
                    f"refusing to replace conflicting fixture document: {path}"
                )
        root.mkdir(parents=True, exist_ok=True)
        for key, path in paths.items():
            if not path.exists():
                path.write_bytes(payloads[key])
    except OSError as exc:
        raise SinteraFixtureVariantError(f"could not write fixture under {root}: {exc}") from exc
    return paths

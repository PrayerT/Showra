"""Strict, deterministic contracts for portfolio simulation scenarios.

Simulation data may enrich a frozen Catalog snapshot in DRY_RUN or SANDBOX, but
the schema deliberately has no way to replace product identity.  Every document
is content addressed so a scenario can be replayed without silently changing its
business inputs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .contracts import (
    CatalogApprovedClaimV1,
    CatalogFactV1,
    CatalogPortfolioProductV1,
    CatalogProductSnapshotV1,
    HashValue,
    JsonObject,
    RFC3339Text,
    UUIDText,
    canonical_sha256,
    validate_catalog_product_snapshot,
)
from .gateway import verify_product_snapshot_content_hash

NonEmptyText = Annotated[StrictStr, Field(min_length=1)]


class StrictSimulationDTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SimulationPortfolioManifestItemV1(StrictSimulationDTO):
    ordinal: StrictInt = Field(ge=1)
    catalog_product_id: UUIDText
    catalog_snapshot_id: UUIDText
    catalog_snapshot_version: StrictInt = Field(ge=1)
    index_content_hash: HashValue
    simulation_override_ref: UUIDText | None


class SimulationPortfolioManifestV1(StrictSimulationDTO):
    contract_version: Literal["1.0"]
    scenario_id: UUIDText
    scenario_version: StrictInt = Field(ge=1)
    catalog_organization_id: UUIDText
    catalog_portfolio_cursor: HashValue
    seed: StrictInt = Field(ge=0)
    product_count: StrictInt = Field(ge=1)
    products: tuple[SimulationPortfolioManifestItemV1, ...] = Field(min_length=1)
    override_bundle_hash: HashValue | None
    generated_at: RFC3339Text
    content_hash: HashValue

    @model_validator(mode="after")
    def complete_unique_manifest(self) -> SimulationPortfolioManifestV1:
        if len(self.products) != self.product_count:
            raise ValueError("product_count must equal the number of manifest products")
        ordinals = [item.ordinal for item in self.products]
        if ordinals != list(range(1, self.product_count + 1)):
            raise ValueError("manifest ordinals must be contiguous and ordered from one")
        for field_name in ("catalog_product_id", "catalog_snapshot_id"):
            values = [getattr(item, field_name) for item in self.products]
            if len(values) != len(set(values)):
                raise ValueError(f"manifest {field_name} values must be unique")
        refs = [item.simulation_override_ref for item in self.products]
        non_null_refs = [ref for ref in refs if ref is not None]
        if len(non_null_refs) != len(set(non_null_refs)):
            raise ValueError("manifest simulation_override_ref values must be unique")
        return self


class SimulationEvidenceV1(StrictSimulationDTO):
    evidence_id: UUIDText
    evidence_type: Literal[
        "SIMULATED_USER_DECLARATION",
        "SIMULATED_POLICY_ASSUMPTION",
    ]
    source_ref: NonEmptyText
    statement: NonEmptyText
    content_hash: HashValue


class SimulationProductOverrideV1(StrictSimulationDTO):
    contract_version: Literal["1.0"]
    override_id: UUIDText
    scenario_id: UUIDText
    version: StrictInt = Field(ge=1)
    catalog_product_id: UUIDText
    base_catalog_snapshot_id: UUIDText
    base_catalog_snapshot_version: StrictInt = Field(ge=1)
    base_content_hash: HashValue
    approved_claims: tuple[CatalogApprovedClaimV1, ...] | None
    applications: tuple[CatalogFactV1, ...] | None
    technical_constraints: tuple[CatalogFactV1, ...] | None
    commercial_constraints: JsonObject | None
    capacity_snapshot: JsonObject | None
    certification_snapshot: JsonObject | None
    cta_capabilities: tuple[StrictStr, ...] | None
    evidence: tuple[SimulationEvidenceV1, ...]
    reason_codes: tuple[NonEmptyText, ...] = Field(min_length=1)
    source_refs: tuple[NonEmptyText, ...] = Field(min_length=1)
    content_hash: HashValue

    @field_validator("cta_capabilities", "reason_codes", "source_refs")
    @classmethod
    def unique_text_items(cls, values):
        if values is not None and len(values) != len(set(values)):
            raise ValueError("items must be unique")
        return values

    @field_validator("capacity_snapshot")
    @classmethod
    def valid_capacity_status(cls, value: JsonObject | None) -> JsonObject | None:
        if value is not None and value.get("status") not in {
            "AVAILABLE",
            "CONSTRAINED",
            "UNAVAILABLE",
            "UNKNOWN",
        }:
            raise ValueError("capacity_snapshot.status is required and must be valid")
        return value

    @model_validator(mode="after")
    def unique_and_resolvable_simulation_evidence(self) -> SimulationProductOverrideV1:
        evidence_ids = [item.evidence_id for item in self.evidence]
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValueError("simulation evidence IDs must be unique")
        available = set(evidence_ids)
        referenced: set[str] = set()
        for claim in self.approved_claims or ():
            referenced.update(claim.evidence_ids)
        facts = (self.applications or ()) + (self.technical_constraints or ())
        for fact in facts:
            referenced.update(fact.evidence_ids)
        if not referenced.issubset(available):
            raise ValueError("override facts and claims must reference override evidence")
        return self


class SimulationOverrideBundleV1(StrictSimulationDTO):
    contract_version: Literal["1.0"]
    scenario_id: UUIDText
    overrides: tuple[SimulationProductOverrideV1, ...]

    @model_validator(mode="after")
    def one_scenario_and_unique_overrides(self) -> SimulationOverrideBundleV1:
        override_ids = [item.override_id for item in self.overrides]
        if override_ids != sorted(override_ids):
            raise ValueError("override bundle must be sorted by override_id")
        if len(override_ids) != len(set(override_ids)):
            raise ValueError("override IDs must be unique")
        if any(item.scenario_id != self.scenario_id for item in self.overrides):
            raise ValueError("all overrides must belong to the bundle scenario")
        return self


class FrozenScenarioCatalogProductV1(StrictSimulationDTO):
    ordinal: StrictInt = Field(ge=1)
    index: CatalogPortfolioProductV1


class FrozenScenarioCatalogBundleV1(StrictSimulationDTO):
    contract_version: Literal["1.0"]
    scenario_id: UUIDText
    catalog_organization_id: UUIDText
    catalog_portfolio_cursor: HashValue
    captured_at: RFC3339Text
    product_count: StrictInt = Field(ge=1)
    products: tuple[FrozenScenarioCatalogProductV1, ...] = Field(min_length=1)
    product_snapshots: tuple[CatalogProductSnapshotV1, ...]
    content_hash: HashValue

    @model_validator(mode="after")
    def complete_unique_bundle(self) -> FrozenScenarioCatalogBundleV1:
        if self.product_count != len(self.products):
            raise ValueError("frozen product_count must match products")
        ordinals = [item.ordinal for item in self.products]
        if ordinals != list(range(1, self.product_count + 1)):
            raise ValueError("frozen product ordinals must be contiguous and ordered")
        product_ids = [item.index.product_id for item in self.products]
        snapshot_ids = [item.index.snapshot_id for item in self.products]
        if len(product_ids) != len(set(product_ids)):
            raise ValueError("frozen product IDs must be unique")
        if len(snapshot_ids) != len(set(snapshot_ids)):
            raise ValueError("frozen snapshot IDs must be unique")
        if any(
            snapshot.catalog_organization_id != self.catalog_organization_id
            for snapshot in self.product_snapshots
        ):
            raise ValueError("frozen snapshots must belong to the bundle organization")
        detail_ids = [snapshot.snapshot_id for snapshot in self.product_snapshots]
        if len(detail_ids) != len(set(detail_ids)):
            raise ValueError("frozen detail snapshot IDs must be unique")
        index_by_snapshot = {item.index.snapshot_id: item.index for item in self.products}
        for snapshot in self.product_snapshots:
            index = index_by_snapshot.get(snapshot.snapshot_id)
            if index is None:
                raise ValueError("frozen detail snapshot is outside the product index")
            expected = (
                (index.product_id, snapshot.catalog_product_id, "product"),
                (index.snapshot_version, snapshot.snapshot_version, "snapshot version"),
                (index.sequence, snapshot.sequence, "sequence"),
                (index.content_hash, snapshot.content_hash, "content hash"),
            )
            mismatch = next(
                (label for actual, wanted, label in expected if actual != wanted),
                None,
            )
            if mismatch:
                raise ValueError(f"frozen Catalog {mismatch} mismatch")
        return self


@dataclass(frozen=True, slots=True)
class ValidatedScenarioPortfolio:
    manifest: SimulationPortfolioManifestV1
    overrides_by_id: Mapping[str, SimulationProductOverrideV1]


@dataclass(frozen=True, slots=True)
class EffectiveProductSnapshot:
    snapshot: CatalogProductSnapshotV1
    catalog_source_document: Mapping[str, JsonValue]
    catalog_content_hash: str
    simulation_override: SimulationProductOverrideV1 | None


def _hash_document(document: BaseModel | Mapping[str, Any]) -> str:
    if isinstance(document, BaseModel):
        payload = document.model_dump(mode="json")
    else:
        payload = dict(document)
    if "content_hash" not in payload:
        raise ValueError("content-addressed simulation document is missing content_hash")
    payload.pop("content_hash")
    return canonical_sha256(payload)


def validate_manifest_hash(manifest: SimulationPortfolioManifestV1) -> None:
    if _hash_document(manifest) != manifest.content_hash:
        raise ValueError("scenario manifest content_hash mismatch")


def validate_override_hash(override: SimulationProductOverrideV1) -> None:
    if _hash_document(override) != override.content_hash:
        raise ValueError("simulation override content_hash mismatch")
    for evidence in override.evidence:
        if _hash_document(evidence) != evidence.content_hash:
            raise ValueError("simulation evidence content_hash mismatch")


def override_bundle_hash(bundle: SimulationOverrideBundleV1) -> str:
    return canonical_sha256(bundle)


def validate_frozen_catalog_bundle(
    payload: FrozenScenarioCatalogBundleV1 | Mapping[str, Any],
    *,
    expected_manifest: SimulationPortfolioManifestV1 | None = None,
) -> FrozenScenarioCatalogBundleV1:
    bundle = (
        payload
        if isinstance(payload, FrozenScenarioCatalogBundleV1)
        else FrozenScenarioCatalogBundleV1.model_validate(payload)
    )
    if _hash_document(bundle) != bundle.content_hash:
        raise ValueError("frozen Catalog bundle content_hash mismatch")
    if bundle.product_count != 50:
        raise ValueError("the SINTERA frozen Catalog bundle must contain exactly 50 products")
    index_by_snapshot = {item.index.snapshot_id: item.index for item in bundle.products}
    for snapshot in bundle.product_snapshots:
        verify_product_snapshot_content_hash(
            snapshot,
            expected_content_hash=index_by_snapshot[snapshot.snapshot_id].content_hash,
        )
    if expected_manifest is not None:
        if (
            bundle.scenario_id != expected_manifest.scenario_id
            or bundle.catalog_organization_id != expected_manifest.catalog_organization_id
            or bundle.catalog_portfolio_cursor != expected_manifest.catalog_portfolio_cursor
            or bundle.product_count != expected_manifest.product_count
        ):
            raise ValueError("frozen Catalog bundle scope does not match scenario manifest")
        for frozen, manifest_item in zip(
            bundle.products,
            expected_manifest.products,
            strict=True,
        ):
            expected = (
                (frozen.ordinal, manifest_item.ordinal),
                (frozen.index.product_id, manifest_item.catalog_product_id),
                (frozen.index.snapshot_id, manifest_item.catalog_snapshot_id),
                (frozen.index.snapshot_version, manifest_item.catalog_snapshot_version),
                (frozen.index.content_hash, manifest_item.index_content_hash),
            )
            if any(actual != wanted for actual, wanted in expected):
                raise ValueError("frozen Catalog product does not match scenario manifest")
        required_detail_ids = {
            item.catalog_snapshot_id
            for item in expected_manifest.products
            if item.simulation_override_ref is not None
        }
        actual_detail_ids = {snapshot.snapshot_id for snapshot in bundle.product_snapshots}
        if actual_detail_ids != required_detail_ids:
            raise ValueError("frozen Catalog details must exactly match manifest detail candidates")
    return bundle


def validate_sintera_scenario_portfolio(
    manifest_payload: SimulationPortfolioManifestV1 | Mapping[str, Any],
    override_payloads: Sequence[SimulationProductOverrideV1 | Mapping[str, Any]],
    *,
    expected_catalog_organization_id: str | None = None,
    expected_portfolio_cursor: str | None = None,
) -> ValidatedScenarioPortfolio:
    """Validate the Slice 2 oracle before any Assessment or Artifact exists."""

    manifest = (
        manifest_payload
        if isinstance(manifest_payload, SimulationPortfolioManifestV1)
        else SimulationPortfolioManifestV1.model_validate(manifest_payload)
    )
    validate_manifest_hash(manifest)
    if manifest.product_count != 50:
        raise ValueError("the SINTERA Slice 2 scenario must contain exactly 50 products")
    if (
        expected_catalog_organization_id is not None
        and manifest.catalog_organization_id != expected_catalog_organization_id
    ):
        raise ValueError("scenario Catalog organization mismatch")
    if (
        expected_portfolio_cursor is not None
        and manifest.catalog_portfolio_cursor != expected_portfolio_cursor
    ):
        raise ValueError("scenario portfolio cursor mismatch")

    overrides = tuple(
        item
        if isinstance(item, SimulationProductOverrideV1)
        else SimulationProductOverrideV1.model_validate(item)
        for item in override_payloads
    )
    for override in overrides:
        validate_override_hash(override)
    bundle = SimulationOverrideBundleV1(
        contract_version="1.0",
        scenario_id=manifest.scenario_id,
        overrides=tuple(sorted(overrides, key=lambda item: item.override_id)),
    )
    computed_bundle_hash = override_bundle_hash(bundle) if overrides else None
    if manifest.override_bundle_hash != computed_bundle_hash:
        raise ValueError("scenario override_bundle_hash mismatch")

    overrides_by_id = {item.override_id: item for item in overrides}
    manifest_refs = {
        item.simulation_override_ref
        for item in manifest.products
        if item.simulation_override_ref is not None
    }
    if manifest_refs != set(overrides_by_id):
        raise ValueError("manifest override references and override bundle do not match")
    for item in manifest.products:
        if item.simulation_override_ref is None:
            continue
        override = overrides_by_id[item.simulation_override_ref]
        expected = (
            (override.scenario_id, manifest.scenario_id, "scenario"),
            (override.catalog_product_id, item.catalog_product_id, "product"),
            (override.base_catalog_snapshot_id, item.catalog_snapshot_id, "snapshot"),
            (
                override.base_catalog_snapshot_version,
                item.catalog_snapshot_version,
                "snapshot version",
            ),
            (override.base_content_hash, item.index_content_hash, "base hash"),
        )
        mismatch = next((label for actual, wanted, label in expected if actual != wanted), None)
        if mismatch:
            raise ValueError(f"simulation override {mismatch} does not match manifest")
    return ValidatedScenarioPortfolio(manifest=manifest, overrides_by_id=overrides_by_id)


def materialize_effective_product_snapshot(
    catalog_snapshot: CatalogProductSnapshotV1 | Mapping[str, Any],
    *,
    manifest_item: SimulationPortfolioManifestItemV1,
    override: SimulationProductOverrideV1 | None,
) -> EffectiveProductSnapshot:
    """Verify Catalog bytes first, then apply only the declared enrichment fields."""

    base = verify_product_snapshot_content_hash(
        catalog_snapshot,
        expected_content_hash=manifest_item.index_content_hash,
    )
    expected_identity = (
        (base.catalog_product_id, manifest_item.catalog_product_id, "product"),
        (base.snapshot_id, manifest_item.catalog_snapshot_id, "snapshot"),
        (base.snapshot_version, manifest_item.catalog_snapshot_version, "snapshot version"),
    )
    mismatch = next(
        (label for actual, wanted, label in expected_identity if actual != wanted),
        None,
    )
    if mismatch:
        raise ValueError(f"Catalog {mismatch} does not match scenario manifest")
    catalog_document = base.model_dump(mode="json")
    if override is None:
        if manifest_item.simulation_override_ref is not None:
            raise ValueError("manifest requires a simulation override")
        return EffectiveProductSnapshot(
            snapshot=base,
            catalog_source_document=catalog_document,
            catalog_content_hash=base.content_hash,
            simulation_override=None,
        )
    if manifest_item.simulation_override_ref != override.override_id:
        raise ValueError("simulation override does not match manifest reference")
    validate_override_hash(override)
    if (
        override.catalog_product_id != base.catalog_product_id
        or override.base_catalog_snapshot_id != base.snapshot_id
        or override.base_catalog_snapshot_version != base.snapshot_version
        or override.base_content_hash != base.content_hash
    ):
        raise ValueError("simulation override does not match the verified Catalog snapshot")

    effective = dict(catalog_document)
    for field_name in (
        "approved_claims",
        "applications",
        "technical_constraints",
        "commercial_constraints",
        "capacity_snapshot",
        "certification_snapshot",
        "cta_capabilities",
    ):
        value = getattr(override, field_name)
        if value is not None:
            if isinstance(value, tuple):
                effective[field_name] = [
                    item.model_dump(mode="json") if isinstance(item, BaseModel) else item
                    for item in value
                ]
            else:
                effective[field_name] = value
    evidence_refs = {item["evidence_id"]: item for item in effective.get("evidence_refs", [])}
    for evidence in override.evidence:
        evidence_refs[evidence.evidence_id] = {
            "evidence_id": evidence.evidence_id,
            "content_hash": evidence.content_hash,
        }
    effective["evidence_refs"] = [evidence_refs[key] for key in sorted(evidence_refs)]
    effective["content_hash"] = canonical_sha256(
        {key: value for key, value in effective.items() if key != "content_hash"}
    )
    parsed = validate_catalog_product_snapshot(effective)
    return EffectiveProductSnapshot(
        snapshot=parsed,
        catalog_source_document=catalog_document,
        catalog_content_hash=base.content_hash,
        simulation_override=override,
    )

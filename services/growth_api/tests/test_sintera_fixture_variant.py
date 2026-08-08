from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from portfolio.contracts import (
    canonical_sha256,
    recompute_product_snapshot_content_hash,
)
from portfolio.management.commands.run_sintera_slice2_acceptance import (
    load_sintera_slice2_fixture,
)
from portfolio.scan_services import (
    SINTERA_JOURNEY_PROVIDER_FIXTURE_VERSIONS,
    SINTERA_JOURNEY_TIMELINE_REF,
    _scenario_provider_context,
)
from portfolio.simulation import override_bundle_hash
from portfolio.sintera_fixture_variant import (
    SinteraFixtureDocuments,
    SinteraFixtureVariantError,
    rebase_sintera_slice2_fixture,
    write_sintera_slice2_fixture,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "portfolio" / "sintera_slice2_v1"


@pytest.fixture
def base_fixture():
    return load_sintera_slice2_fixture(FIXTURE_DIR)


def _declared_hash(document: dict) -> str:
    payload = dict(document)
    declared = payload.pop("content_hash")
    assert declared == canonical_sha256(payload)
    return declared


def _global_primary_keys(fixture: SinteraFixtureDocuments) -> set[str]:
    identifiers = [
        fixture.manifest.catalog_organization_id,
        fixture.manifest.scenario_id,
        *(item.catalog_product_id for item in fixture.manifest.products),
        *(item.catalog_snapshot_id for item in fixture.manifest.products),
        *(item.override_id for item in fixture.overrides.overrides),
        *(
            evidence.evidence_id
            for override in fixture.overrides.overrides
            for evidence in override.evidence
        ),
        *(
            evidence.evidence_id
            for snapshot in fixture.catalog.product_snapshots
            for evidence in snapshot.evidence_refs
        ),
    ]
    assert len(identifiers) == len(set(identifiers))
    return set(identifiers)


def test_rebase_preserves_50_product_oracle_and_recomputes_full_hash_chain(
    base_fixture,
    tmp_path: Path,
) -> None:
    variant = rebase_sintera_slice2_fixture(base_fixture, "supplier-alpha")

    assert variant.manifest.product_count == 50
    assert len(variant.catalog.products) == 50
    assert len(variant.catalog.product_snapshots) == 12
    assert variant.oracle["ready_model_numbers"] == base_fixture.oracle["ready_model_numbers"]
    assert (
        variant.oracle["review_required_model_numbers"]
        == base_fixture.oracle["review_required_model_numbers"]
    )
    assert (
        variant.oracle["not_ready_model_numbers"] == base_fixture.oracle["not_ready_model_numbers"]
    )
    assert [item.index.model_number for item in variant.catalog.products] == [
        item.index.model_number for item in base_fixture.catalog.products
    ]

    assert variant.manifest.catalog_organization_id != (
        base_fixture.manifest.catalog_organization_id
    )
    assert variant.manifest.scenario_id != base_fixture.manifest.scenario_id
    assert variant.manifest.catalog_portfolio_cursor != (
        base_fixture.manifest.catalog_portfolio_cursor
    )
    assert all(
        rebased.index.content_hash != original.index.content_hash
        for original, rebased in zip(
            base_fixture.catalog.products,
            variant.catalog.products,
            strict=True,
        )
    )

    detail_hashes = {
        snapshot.snapshot_id: snapshot.content_hash
        for snapshot in variant.catalog.product_snapshots
    }
    for snapshot in variant.catalog.product_snapshots:
        assert snapshot.content_hash == recompute_product_snapshot_content_hash(snapshot)
    for item in variant.manifest.products:
        if item.catalog_snapshot_id in detail_hashes:
            assert item.index_content_hash == detail_hashes[item.catalog_snapshot_id]

    for override in variant.overrides.overrides:
        _declared_hash(override.model_dump(mode="json"))
        for evidence in override.evidence:
            _declared_hash(evidence.model_dump(mode="json"))
    assert variant.manifest.override_bundle_hash == override_bundle_hash(variant.overrides)
    _declared_hash(variant.manifest.model_dump(mode="json"))
    _declared_hash(variant.catalog.model_dump(mode="json"))
    _declared_hash(variant.oracle)

    paths = write_sintera_slice2_fixture(variant, tmp_path / "variant")
    assert set(paths) == {"manifest", "overrides", "catalog", "oracle"}
    reloaded = load_sintera_slice2_fixture(tmp_path / "variant")
    assert reloaded.manifest == variant.manifest
    assert reloaded.overrides == variant.overrides
    assert reloaded.catalog == variant.catalog
    assert reloaded.oracle == variant.oracle


def test_same_tenant_replay_is_byte_identical_and_write_is_idempotent(
    base_fixture,
    tmp_path: Path,
) -> None:
    first = rebase_sintera_slice2_fixture(base_fixture, "supplier-stable")
    second = rebase_sintera_slice2_fixture(base_fixture, "supplier-stable")
    assert first.manifest == second.manifest
    assert first.overrides == second.overrides
    assert first.catalog == second.catalog
    assert first.oracle == second.oracle

    first_paths = write_sintera_slice2_fixture(first, tmp_path / "first")
    original_bytes = {key: path.read_bytes() for key, path in first_paths.items()}
    replay_paths = write_sintera_slice2_fixture(second, tmp_path / "first")
    assert {key: path.read_bytes() for key, path in replay_paths.items()} == original_bytes

    second_paths = write_sintera_slice2_fixture(second, tmp_path / "second")
    assert {key: path.read_bytes() for key, path in second_paths.items()} == original_bytes


def test_two_tenants_have_disjoint_global_primary_keys(base_fixture) -> None:
    first = rebase_sintera_slice2_fixture(base_fixture, "supplier-one")
    second = rebase_sintera_slice2_fixture(base_fixture, "supplier-two")

    first_ids = _global_primary_keys(first)
    second_ids = _global_primary_keys(second)
    assert first_ids.isdisjoint(second_ids)
    assert first.manifest.content_hash != second.manifest.content_hash
    assert first.catalog.content_hash != second.catalog.content_hash
    assert first.oracle["content_hash"] != second.oracle["content_hash"]


def test_rebased_fixture_pins_the_complete_journey_provider_timeline(base_fixture) -> None:
    variant = rebase_sintera_slice2_fixture(base_fixture, "supplier-timeline")

    base_versions, base_timeline = _scenario_provider_context(base_fixture.manifest)
    variant_versions, variant_timeline = _scenario_provider_context(variant.manifest)

    assert base_versions == {"catalog": "sintera_slice2_v1"}
    assert base_timeline == ""
    assert variant_versions == SINTERA_JOURNEY_PROVIDER_FIXTURE_VERSIONS
    assert variant_timeline == SINTERA_JOURNEY_TIMELINE_REF


@pytest.mark.parametrize(
    "tenant_key",
    ["", "Supplier-A", " supplier-a", "supplier/a", "供应商-a", "a" * 129],
)
def test_invalid_tenant_key_fails_closed(base_fixture, tenant_key: str) -> None:
    with pytest.raises(SinteraFixtureVariantError, match="tenant_key must match"):
        rebase_sintera_slice2_fixture(base_fixture, tenant_key)


def test_tampered_base_or_output_fails_closed(
    base_fixture,
    tmp_path: Path,
) -> None:
    tampered_manifest = base_fixture.manifest.model_copy(
        update={"seed": base_fixture.manifest.seed + 1}
    )
    tampered_base = replace(base_fixture, manifest=tampered_manifest)
    with pytest.raises(SinteraFixtureVariantError, match="manifest content_hash mismatch"):
        rebase_sintera_slice2_fixture(tampered_base, "supplier-tampered")

    variant = rebase_sintera_slice2_fixture(base_fixture, "supplier-output")
    output_dir = tmp_path / "output"
    paths = write_sintera_slice2_fixture(variant, output_dir)
    tampered_oracle = json.loads(paths["oracle"].read_text(encoding="utf-8"))
    tampered_oracle["detail_load_count"] = 13
    paths["oracle"].write_text(json.dumps(tampered_oracle), encoding="utf-8")

    with pytest.raises(SinteraFixtureVariantError, match="conflicting fixture document"):
        write_sintera_slice2_fixture(variant, output_dir)

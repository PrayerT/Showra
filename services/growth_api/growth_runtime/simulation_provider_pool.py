"""Tenant/scenario scoped construction for process-local Simulation Providers."""

from __future__ import annotations

from collections.abc import Callable
from threading import Lock
from typing import Protocol


class _Fixture(Protocol):
    scenario_id: str


class ScopedSimulationBundle(Protocol):
    fixture: _Fixture


class SimulationProviderPoolError(RuntimeError):
    """A runtime attempted to reuse Provider state outside its tenant scope."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


class TenantScenarioProviderPool[BundleT: ScopedSimulationBundle]:
    """Return one mutable Provider bundle per organization/runtime Scenario.

    Temporal Workers are shared across tenants.  The frozen fixture deliberately
    reuses endpoint and event IDs, so a Worker-global bundle would let an earlier
    tenant populate validation/idempotency ledgers for a later one.  This cache
    makes the complete persisted Scenario identity part of the construction key.

    An explicitly injected bundle remains useful for deterministic tests.  It is
    bound to the first requested scope and then fails closed on cross-scope use.
    """

    def __init__(
        self,
        *,
        provider_scenario_ref: str,
        factory: Callable[[str, str], BundleT],
        fixed_bundle: BundleT | None = None,
    ) -> None:
        if not provider_scenario_ref.strip():
            raise ValueError("provider_scenario_ref must be non-empty")
        self._provider_scenario_ref = provider_scenario_ref
        self._factory = factory
        self._fixed_bundle = fixed_bundle
        self._fixed_scope: tuple[str, str, str] | None = None
        self._bundles: dict[tuple[str, str, str], BundleT] = {}
        self._lock = Lock()
        if fixed_bundle is not None:
            self._assert_fixture(fixed_bundle)

    def resolve(
        self,
        *,
        organization_id: str,
        scenario_id: str,
        provider_scenario_ref: str,
    ) -> BundleT:
        if not organization_id.strip() or not scenario_id.strip():
            raise SimulationProviderPoolError(
                "SIMULATION_PROVIDER_SCOPE_INVALID",
                "organization and persisted Scenario IDs are required",
            )
        if provider_scenario_ref != self._provider_scenario_ref:
            raise SimulationProviderPoolError(
                "SIMULATION_PROVIDER_SCENARIO_MISMATCH",
                "runtime input does not match the admitted Provider Scenario",
            )
        scope = (organization_id, scenario_id, provider_scenario_ref)
        with self._lock:
            if self._fixed_bundle is not None:
                if self._fixed_scope is None:
                    self._fixed_scope = scope
                elif self._fixed_scope != scope:
                    raise SimulationProviderPoolError(
                        "SIMULATION_PROVIDER_TENANT_SCOPE_MISMATCH",
                        "an injected Provider bundle cannot be shared across tenant Scenarios",
                    )
                return self._fixed_bundle
            bundle = self._bundles.get(scope)
            if bundle is None:
                bundle = self._factory(organization_id, scenario_id)
                self._assert_fixture(bundle)
                self._bundles[scope] = bundle
            return bundle

    @property
    def bundle_count(self) -> int:
        with self._lock:
            if self._fixed_bundle is not None:
                return int(self._fixed_scope is not None)
            return len(self._bundles)

    def _assert_fixture(self, bundle: BundleT) -> None:
        if bundle.fixture.scenario_id != self._provider_scenario_ref:
            raise SimulationProviderPoolError(
                "SIMULATION_PROVIDER_FIXTURE_MISMATCH",
                "constructed Provider bundle has the wrong frozen fixture",
            )

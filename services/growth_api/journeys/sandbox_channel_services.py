"""Materialize one source-backed SANDBOX Journey through ``CHANNEL_READY``.

This boundary deliberately starts from an already-authorized, running
``SANDBOX_CONTROLLED`` Campaign.  It reuses the canonical account-gate and
Journey application services, admits only unmodified Catalog truth, and binds
the sole corporate-email endpoint to the deployment recipient allowlist.

It performs no Provider network call and creates no page, message, policy
decision, delivery attempt, or LIVE object.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    field_validator,
    model_validator,
)

from audit.models import ActorType, AuditEvent
from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from portfolio.contracts import (
    recompute_product_snapshot_content_hash,
    validate_catalog_product_snapshot,
)
from portfolio.models import (
    ProductMarketHypothesisStatus,
    ProductPromotionStatus,
    ScenarioExecutionProfile,
    SimulationScenarioStatus,
)
from providers.contracts import (
    ChannelEndpoint as ProviderChannelEndpoint,
)
from providers.contracts import (
    DataAuthorizationBasis,
    EndpointStatus,
    EndpointType,
    canonical_sha256,
)
from providers.errors import LiveProviderError
from providers.http_safety import validate_public_https_url
from providers.smtp_channel import SMTP_CHANNEL_PROVIDER_ID
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .account_decisions import (
    AccountDecisionStatus,
    AccountResearchInputV1,
    CanonicalAccountType,
    ProductFamily,
    evaluate_account_research,
)
from .contracts import EvidenceObjectInputV1, JourneyAccountInputV1
from .models import (
    ChannelEndpoint,
    ChannelEndpointStatus,
    DeliveryAttempt,
    EpistemicType,
    EvidenceObject,
    EvidenceScope,
    JourneyStatus,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
)
from .services import create_prospect_journey_from_decision, transition_prospect_journey
from .smtp_services import SMTP_PROVIDER_BINDING_VERSION

SANDBOX_CHANNEL_REASON_CODE = "SANDBOX_CORPORATE_CHANNEL_READY"
SANDBOX_CHANNEL_VALIDATION_VERSION = "sandbox-corporate-channel-v1"
SANDBOX_CHANNEL_MAX_VALIDITY = timedelta(days=30)
SANDBOX_CHANNEL_CLOCK_SKEW = timedelta(minutes=5)

_Identifier = Annotated[
    StrictStr,
    Field(min_length=1, max_length=160, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
_EvidenceRef = Annotated[StrictStr, Field(min_length=1, max_length=512)]
_EmailAddress = Annotated[
    StrictStr,
    Field(min_length=3, max_length=320, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]

_ALLOWED_AUTHORIZATION_BASES = frozenset(
    {
        DataAuthorizationBasis.PUBLIC_CORPORATE,
        DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
    }
)
_REPLAYABLE_STATUSES = frozenset(
    {
        JourneyStatus.CHANNEL_READY,
        JourneyStatus.PAGE_READY,
        JourneyStatus.DELIVERY_READY,
        JourneyStatus.SENT,
        JourneyStatus.ENGAGED,
        JourneyStatus.HANDOFF,
        JourneyStatus.CONVERTED,
        JourneyStatus.REVIEW,
        JourneyStatus.SUPPRESSED,
        JourneyStatus.DELIVERY_FAILED,
        JourneyStatus.CLOSED_NO_RESPONSE,
        JourneyStatus.CLOSED_NOT_CONVERTED,
        JourneyStatus.DO_NOT_CONTACT,
    }
)


class SandboxChannelMaterializationError(ValueError):
    """Fail-closed deterministic service error with a stable reason code."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


class SandboxCorporateChannelInputV1(BaseModel):
    """Frozen validation receipt for one controlled corporate-email target."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        str_strip_whitespace=True,
        validate_default=True,
    )

    schema_version: Literal["showra.growth.sandbox-corporate-channel.v1"] = (
        "showra.growth.sandbox-corporate-channel.v1"
    )
    provider_endpoint_ref: _Identifier
    endpoint_type: Literal[EndpointType.CORPORATE_EMAIL] = EndpointType.CORPORATE_EMAIL
    normalized_endpoint: _EmailAddress
    source_ref: _EvidenceRef
    authorization_basis: DataAuthorizationBasis
    validated_at: AwareDatetime
    valid_until: AwareDatetime

    @field_validator("normalized_endpoint")
    @classmethod
    def canonical_email(cls, value: str) -> str:
        if value != value.casefold():
            raise ValueError("normalized_endpoint must be lowercase canonical text")
        return value

    @model_validator(mode="after")
    def controlled_channel_is_current(self) -> SandboxCorporateChannelInputV1:
        if self.authorization_basis not in _ALLOWED_AUTHORIZATION_BASES:
            raise ValueError("only public-corporate or authorized-commercial evidence is allowed")
        if self.valid_until <= self.validated_at:
            raise ValueError("valid_until must be later than validated_at")
        return self


@dataclass(frozen=True, slots=True)
class SandboxChannelMaterializationResult:
    journey_id: UUID
    journey_status: str
    channel_endpoint_id: UUID
    normalized_endpoint: str
    journey_created: bool
    endpoint_created: bool
    replayed: bool


def _fail(reason_code: str, message: str) -> None:
    raise SandboxChannelMaterializationError(reason_code, message)


def _normalized_label(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return "".join(character for character in normalized if character.isalnum())


_ACCOUNT_TYPE_BY_LABEL = {
    _normalized_label("电动工具 OEM"): CanonicalAccountType.POWER_TOOL_OEM,
    _normalized_label("液压设备 OEM"): CanonicalAccountType.HYDRAULIC_EQUIPMENT_OEM,
    _normalized_label("工业设备 OEM"): CanonicalAccountType.INDUSTRIAL_EQUIPMENT_OEM,
    _normalized_label("粉末冶金零部件厂"): CanonicalAccountType.POWDER_METALLURGY_COMPONENT_MAKER,
}


def _canonical_account_type(value: str) -> CanonicalAccountType:
    result = _ACCOUNT_TYPE_BY_LABEL.get(_normalized_label(value))
    if result is None:
        _fail(
            "SANDBOX_CHANNEL_ACCOUNT_TYPE_UNSUPPORTED",
            "account type is not mapped by the deterministic account-gate rules",
        )
    return result


def _product_text(campaign: AutopilotCampaign) -> str:
    product = campaign.product_snapshot
    fragments = [
        product.product_name,
        product.model_number,
        product.category,
        campaign.hypothesis.application_scenario,
        campaign.hypothesis.downstream_industry,
    ]
    if isinstance(product.applications, list):
        for item in product.applications:
            if not isinstance(item, Mapping):
                continue
            fragments.extend(str(item.get(key, "")) for key in ("key", "value"))
    return _normalized_label(" ".join(fragments))


def _derive_product_family(campaign: AutopilotCampaign) -> ProductFamily:
    text = _product_text(campaign)
    matches: list[ProductFamily] = []
    if any(token in text for token in ("铁粉", "ironpowder")):
        matches.append(ProductFamily.INDUSTRIAL_IRON_POWDER)
    if any(token in text for token in ("齿轮", "gear", "电动工具传动")):
        matches.append(ProductFamily.SINTERED_GEAR)
    if any(token in text for token in ("内外转子", "泵转子", "gerotor", "pumprotor")):
        matches.append(ProductFamily.SINTERED_PUMP_ROTOR)
    if any(token in text for token in ("轴套", "衬套", "bushing", "bearingbush")):
        matches.append(ProductFamily.SINTERED_BEARING_BUSHING)
    unique = tuple(dict.fromkeys(matches))
    if len(unique) != 1:
        _fail(
            "SANDBOX_CHANNEL_PRODUCT_FAMILY_UNDETERMINED",
            "Catalog product and pinned hypothesis do not map to one supported product family",
        )
    return unique[0]


def _parent(campaign: AutopilotCampaign) -> MarketExperiment | GrowthProgram:
    value = campaign.experiment if campaign.experiment_id else campaign.growth_program
    if value is None:
        _fail("SANDBOX_CHANNEL_LINEAGE_INVALID", "Campaign has no experiment/program parent")
    return value


def _assert_catalog_truth(campaign: AutopilotCampaign) -> None:
    product = campaign.product_snapshot
    assessment = campaign.hypothesis.product_promotion_assessment
    try:
        product.full_clean()
        assessment.full_clean()
        document = validate_catalog_product_snapshot(product.catalog_source_document)
        recomputed = recompute_product_snapshot_content_hash(product.catalog_source_document)
    except (DjangoValidationError, TypeError, ValueError) as exc:
        raise SandboxChannelMaterializationError(
            "SANDBOX_CHANNEL_PRODUCT_TRUTH_INVALID",
            "pinned Catalog ProductSnapshot no longer validates",
        ) from exc
    outbound_claims = [
        item
        for item in product.approved_claims
        if isinstance(item, Mapping)
        and item.get("approval_scope") == "OUTBOUND"
        and item.get("claim_id")
        and isinstance(item.get("evidence_ids"), list)
        and item["evidence_ids"]
    ]
    if (
        product.simulation_override_id is not None
        or product.publication_status != "PUBLISHED"
        or product.content_hash != product.catalog_content_hash
        or document.content_hash != product.catalog_content_hash
        or recomputed != product.catalog_content_hash
        or not outbound_claims
        or assessment.status != ProductPromotionStatus.READY
        or assessment.rule_bundle_version != "STRICT_V2"
        or assessment.product_snapshot_id != product.id
        or assessment.portfolio_snapshot_id != product.portfolio_snapshot_id
        or assessment.mandate_id != campaign.mandate_id
        or assessment.mandate_version != campaign.mandate_version
    ):
        _fail(
            "SANDBOX_CHANNEL_PRODUCT_TRUTH_INVALID",
            "Campaign does not pin unmodified STRICT_V2 READY Catalog truth",
        )


def _assert_campaign_scope(campaign: AutopilotCampaign, *, now: datetime) -> None:
    scenario = campaign.scenario
    team = campaign.team
    binding = campaign.runtime_binding
    mandate = campaign.mandate
    hypothesis = campaign.hypothesis
    product = campaign.product_snapshot
    portfolio = product.portfolio_snapshot
    team_run = portfolio.team_run
    assessment = hypothesis.product_promotion_assessment
    parent = _parent(campaign)
    scoped = (campaign, hypothesis, product, portfolio, team_run, assessment, parent)
    if (
        campaign.execution_mode != ExecutionMode.SANDBOX
        or not campaign.simulation
        or scenario is None
        or scenario.execution_mode != ExecutionMode.SANDBOX
        or scenario.execution_profile != ScenarioExecutionProfile.SANDBOX_CONTROLLED
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.validated_at is None
    ):
        _fail(
            "SANDBOX_CHANNEL_SCOPE_REQUIRED",
            "only an ACTIVE SANDBOX_CONTROLLED Scenario lineage is admitted",
        )
    if any(
        row.organization_id != campaign.organization_id
        or row.execution_mode != ExecutionMode.SANDBOX
        or not row.simulation
        or row.scenario_id != scenario.id
        or row.correlation_id != binding.correlation_id
        for row in scoped
    ):
        _fail("SANDBOX_CHANNEL_LINEAGE_INVALID", "mode-bound Campaign lineage is inconsistent")
    if (
        team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or binding.team_id != team.id
        or binding.execution_mode != ExecutionMode.SANDBOX
        or binding.execution_profile != ExecutionProfile.SANDBOX_CONTROLLED
        or not binding.simulation
        or binding.scenario_id != scenario.id
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != campaign.activation_epoch
        or binding.generation != campaign.binding_generation
    ):
        _fail("SANDBOX_CHANNEL_RUNTIME_FENCE_INVALID", "runtime binding is not current")
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.execution_mode != ExecutionMode.SANDBOX
        or mandate.company_growth_team_id != team.id
        or mandate.version != campaign.mandate_version
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
        or EndpointType.CORPORATE_EMAIL.value not in set(mandate.allowed_channels)
        or not isinstance(mandate.allowed_claim_policy, Mapping)
        or mandate.allowed_claim_policy.get("approved_claims_only") is not True
    ):
        _fail("SANDBOX_CHANNEL_MANDATE_FENCE_INVALID", "active Mandate does not authorize scope")
    if (
        campaign.status != AutopilotCampaignStatus.RUNNING
        or campaign.hypothesis_id != hypothesis.id
        or campaign.product_snapshot_id != product.id
        or campaign.runtime_binding_id != binding.id
        or hypothesis.status
        not in {ProductMarketHypothesisStatus.TESTING, ProductMarketHypothesisStatus.VALIDATED}
        or hypothesis.mandate_id != mandate.id
        or hypothesis.mandate_version != mandate.version
        or hypothesis.product_snapshot_id != product.id
        or hypothesis.portfolio_snapshot_id != portfolio.id
        or team_run.runtime_binding_id != binding.id
        or team_run.mandate_id != mandate.id
        or team_run.mandate_version != mandate.version
    ):
        _fail("SANDBOX_CHANNEL_LINEAGE_INVALID", "Campaign/product-market lineage is stale")
    parent_running = (
        isinstance(parent, MarketExperiment) and parent.status == MarketExperimentStatus.RUNNING
    ) or (
        isinstance(parent, GrowthProgram)
        and parent.status
        in {
            GrowthProgramStatus.RAMPING,
            GrowthProgramStatus.ACTIVE,
            GrowthProgramStatus.THROTTLED,
        }
    )
    if (
        not parent_running
        or parent.team_id != team.id
        or parent.mandate_id != mandate.id
        or parent.mandate_version != mandate.version
        or parent.hypothesis_id != hypothesis.id
        or parent.product_snapshot_id != product.id
        or parent.runtime_binding_id != binding.id
    ):
        _fail("SANDBOX_CHANNEL_PARENT_NOT_RUNNABLE", "Campaign parent is not runnable")
    product_id = str(product.catalog_product_id)
    if product_id in {str(value) for value in mandate.excluded_product_ids} or (
        mandate.allowed_product_ids is not None
        and product_id not in {str(value) for value in mandate.allowed_product_ids}
    ):
        _fail("SANDBOX_CHANNEL_PRODUCT_OUT_OF_SCOPE", "Catalog product is outside Mandate")
    _assert_catalog_truth(campaign)


def _safe_public_url(value: str) -> bool:
    try:
        return validate_public_https_url(value) == value
    except LiveProviderError:
        return False


def _assert_account_scope(
    campaign: AutopilotCampaign,
    *,
    account: JourneyAccountInputV1,
    research: AccountResearchInputV1,
    now: datetime,
) -> None:
    mandate = campaign.mandate
    hypothesis = campaign.hypothesis
    expected_account_type = _canonical_account_type(account.account_type)
    allowed_account_types = tuple(
        sorted(
            (_canonical_account_type(value) for value in mandate.allowed_account_types),
            key=str,
        )
    )
    if (
        account.normalized_account_key != account.normalized_account_key.strip()
        or not account.legal_entity_key
        or account.legal_entity_key.upper().startswith("SIMULATION:")
        or not _safe_public_url(account.website)
        or account.discovered_at > now + SANDBOX_CHANNEL_CLOCK_SKEW
        or any(label == "SIMULATION_FIXTURE" for label in account.source_labels)
        or _normalized_label(account.account_type)
        != _normalized_label(hypothesis.target_account_type)
        or _normalized_label(account.downstream_industry)
        != _normalized_label(hypothesis.downstream_industry)
        or account.geographic_region != hypothesis.geographic_region
        or account.geographic_region not in set(mandate.allowed_regions)
        or account.geographic_region in set(mandate.blocked_regions)
        or account.downstream_industry in set(mandate.blocked_industries)
        or account.account_type not in set(mandate.allowed_account_types)
    ):
        _fail(
            "SANDBOX_CHANNEL_ACCOUNT_SCOPE_INVALID",
            "source account is not a real enterprise inside the pinned hypothesis/Mandate",
        )
    if (
        research.account_ref != f"account:{account.normalized_account_key}"
        or research.product_market_hypothesis_ref
        != f"hypothesis:{hypothesis.id}:v{hypothesis.version}"
        or research.product_family != _derive_product_family(campaign)
        or research.account_region != account.geographic_region
        or research.allowed_regions != tuple(sorted(mandate.allowed_regions))
        or research.blocked_regions != tuple(sorted(mandate.blocked_regions))
        or research.account_type != expected_account_type
        or research.allowed_account_types != allowed_account_types
    ):
        _fail(
            "SANDBOX_CHANNEL_ACCOUNT_DECISION_SCOPE_INVALID",
            "account-gate input is not pinned to server-owned product, market, and Mandate scope",
        )


def _assert_source_evidence(
    *,
    account: JourneyAccountInputV1,
    research: AccountResearchInputV1,
    evidence: Sequence[EvidenceObjectInputV1],
    now: datetime,
) -> dict[str, EvidenceObjectInputV1]:
    refs = [item.evidence_ref for item in evidence]
    if not refs or len(refs) != len(set(refs)):
        _fail("SANDBOX_CHANNEL_EVIDENCE_INVALID", "evidence refs must be non-empty and unique")
    by_ref: dict[str, EvidenceObjectInputV1] = {}
    expected_subject = f"account:{account.normalized_account_key}"
    for item in evidence:
        if (
            item.legal_basis not in {value.value for value in _ALLOWED_AUTHORIZATION_BASES}
            or item.source_type == DataAuthorizationBasis.SIMULATION_FIXTURE.value
            or not _safe_public_url(item.source_url)
            or not _safe_public_url(item.canonical_url)
            or item.subject_entity_ref != expected_subject
            or item.fetched_at > now + SANDBOX_CHANNEL_CLOCK_SKEW
            or (
                item.published_at is not None
                and item.published_at > now + SANDBOX_CHANNEL_CLOCK_SKEW
            )
            or (
                item.observed_at is not None and item.observed_at > now + SANDBOX_CHANNEL_CLOCK_SKEW
            )
            or (item.valid_until is not None and item.valid_until <= now)
            or item.epistemic_type
            not in {EpistemicType.VERIFIED_FACT, EpistemicType.SUPPORTED_INFERENCE}
            or item.confidence < 0.5
            or item.contradiction_refs
            or (isinstance(item.object_value, Mapping) and item.object_value.get("simulation"))
        ):
            _fail(
                "SANDBOX_CHANNEL_EVIDENCE_INVALID",
                "account evidence is not current public/authorized enterprise evidence",
            )
        by_ref[item.evidence_ref] = item
    decision_refs = {
        ref
        for values in (
            research.evidence.entity_identity,
            research.evidence.product_family,
            research.evidence.direct_procurement_chain,
            research.evidence.application_technical_fit,
            research.evidence.region,
            research.evidence.account_type,
            research.evidence.exclusion,
            research.evidence.mandate_scope,
        )
        for ref in values
    }
    if not decision_refs.issubset(by_ref):
        _fail(
            "SANDBOX_CHANNEL_EVIDENCE_INCOMPLETE",
            "account-gate input references evidence outside the frozen source set",
        )
    return by_ref


def _configured_recipient_allowlist() -> frozenset[str]:
    raw = getattr(settings, "GROWTH_SMTP_SANDBOX_ALLOWLIST", ()) or ()
    values = (
        tuple(raw)
        if not isinstance(raw, str)
        else tuple(item.strip() for item in raw.split(",") if item.strip())
    )
    if any(not isinstance(value, str) for value in values):
        _fail(
            "SANDBOX_CHANNEL_ALLOWLIST_INVALID",
            "deployment SANDBOX SMTP recipient allowlist contains a non-string value",
        )
    normalized = tuple(value.casefold() for value in values)
    if not normalized or any(
        value != original for value, original in zip(normalized, values, strict=True)
    ):
        _fail(
            "SANDBOX_CHANNEL_ALLOWLIST_INVALID",
            "deployment SANDBOX SMTP recipient allowlist is empty or non-canonical",
        )
    return frozenset(normalized)


def _channel_document(
    *,
    account: JourneyAccountInputV1,
    channel: SandboxCorporateChannelInputV1,
) -> tuple[ProviderChannelEndpoint, dict[str, object]]:
    values: dict[str, object] = {
        "endpoint_id": channel.provider_endpoint_ref,
        "provider_id": SMTP_CHANNEL_PROVIDER_ID,
        "account_key": account.normalized_account_key,
        "endpoint_type": EndpointType.CORPORATE_EMAIL,
        "normalized_endpoint": channel.normalized_endpoint,
        "source_ref": channel.source_ref,
        "authorization_basis": channel.authorization_basis,
        "status": EndpointStatus.VALID,
        "simulation": True,
    }
    provider_endpoint = ProviderChannelEndpoint(
        **values,
        content_hash=canonical_sha256(values),
    )
    return provider_endpoint, values


def _assert_channel_input(
    *,
    account: JourneyAccountInputV1,
    channel: SandboxCorporateChannelInputV1,
    evidence_by_ref: Mapping[str, EvidenceObjectInputV1],
    now: datetime,
) -> ProviderChannelEndpoint:
    allowlist = _configured_recipient_allowlist()
    source = evidence_by_ref.get(channel.source_ref)
    if (
        channel.normalized_endpoint not in allowlist
        or channel.validated_at > now
        or channel.valid_until <= now
        or channel.valid_until - channel.validated_at > SANDBOX_CHANNEL_MAX_VALIDITY
        or source is None
        or source.scope != EvidenceScope.CHANNEL
        or source.epistemic_type != EpistemicType.VERIFIED_FACT
        or source.legal_basis != channel.authorization_basis.value
        or source.valid_until is None
        or source.valid_until < channel.valid_until
        or source.object_value.get("endpoint_type") != EndpointType.CORPORATE_EMAIL.value
        or source.object_value.get("normalized_endpoint") != channel.normalized_endpoint
    ):
        _fail(
            "SANDBOX_CHANNEL_ENDPOINT_NOT_ADMITTED",
            "corporate endpoint is not source-backed, current, and deployment-allowlisted",
        )
    provider_endpoint, _document = _channel_document(account=account, channel=channel)
    return provider_endpoint


def _persisted_evidence_matches(
    journey: ProspectJourney,
    evidence: Sequence[EvidenceObjectInputV1],
) -> bool:
    persisted = {
        item.evidence_ref: item
        for item in EvidenceObject.objects.filter(journey=journey).order_by("id")
    }
    if set(persisted) != {item.evidence_ref for item in evidence}:
        return False
    return all(
        persisted[item.evidence_ref].content_hash == item.content_hash
        and persisted[item.evidence_ref].source_url == item.source_url
        and persisted[item.evidence_ref].canonical_url == item.canonical_url
        and persisted[item.evidence_ref].subject_entity_ref == item.subject_entity_ref
        and persisted[item.evidence_ref].predicate == item.predicate
        and persisted[item.evidence_ref].object_value == item.object_value
        and persisted[item.evidence_ref].legal_basis == item.legal_basis
        for item in evidence
    )


def _endpoint_matches(
    endpoint: ChannelEndpoint,
    *,
    campaign: AutopilotCampaign,
    channel: SandboxCorporateChannelInputV1,
    provider_endpoint: ProviderChannelEndpoint,
) -> bool:
    return bool(
        endpoint.organization_id == campaign.organization_id
        and endpoint.execution_mode == ExecutionMode.SANDBOX
        and endpoint.simulation
        and endpoint.scenario_id == campaign.scenario_id
        and endpoint.correlation_id == campaign.correlation_id
        and endpoint.provider_binding_version == SMTP_PROVIDER_BINDING_VERSION
        and endpoint.provider_scenario_ref == str(campaign.scenario_id)
        and endpoint.provider_endpoint_ref == channel.provider_endpoint_ref
        and endpoint.endpoint_type == EndpointType.CORPORATE_EMAIL.value
        and endpoint.normalized_endpoint == channel.normalized_endpoint
        and endpoint.source_ref == channel.source_ref
        and endpoint.authorization_basis == channel.authorization_basis.value
        and endpoint.validation_version == SANDBOX_CHANNEL_VALIDATION_VERSION
        and endpoint.status == ChannelEndpointStatus.VALID
        and endpoint.validated_at == channel.validated_at
        and endpoint.valid_until == channel.valid_until
        and endpoint.content_hash == provider_endpoint.content_hash
    )


@transaction.atomic
def materialize_sandbox_channel_ready_journey(
    *,
    organization_id: UUID,
    campaign_id: UUID,
    account: JourneyAccountInputV1,
    research_input: AccountResearchInputV1,
    evidence: Sequence[EvidenceObjectInputV1],
    channel: SandboxCorporateChannelInputV1,
    request_id: str = "",
) -> SandboxChannelMaterializationResult:
    """Persist one standard SANDBOX Journey and its validated corporate channel.

    Replays are keyed by the Campaign/account natural key and the immutable
    source/channel hashes.  A conflicting replay fails closed.  The function
    never invokes a network Provider and never crosses the delivery boundary.
    """

    if not isinstance(organization_id, UUID) or not isinstance(campaign_id, UUID):
        _fail("SANDBOX_CHANNEL_INPUT_INVALID", "organization_id and campaign_id must be UUIDs")
    if not isinstance(request_id, str) or request_id != request_id.strip() or len(request_id) > 64:
        _fail("SANDBOX_CHANNEL_INPUT_INVALID", "request_id must be canonical and at most 64 chars")
    try:
        campaign = (
            AutopilotCampaign.objects.select_for_update(of=("self",))
            .select_related(
                "scenario",
                "team",
                "mandate",
                "hypothesis__product_promotion_assessment",
                "product_snapshot__portfolio_snapshot__team_run",
                "runtime_binding",
                "experiment",
                "growth_program",
            )
            .get(id=campaign_id, organization_id=organization_id)
        )
    except AutopilotCampaign.DoesNotExist as exc:
        raise SandboxChannelMaterializationError(
            "SANDBOX_CHANNEL_CAMPAIGN_NOT_FOUND",
            "Campaign is unavailable in this organization",
        ) from exc

    now = timezone.now()
    _assert_campaign_scope(campaign, now=now)
    _assert_account_scope(campaign, account=account, research=research_input, now=now)
    frozen_evidence = tuple(evidence)
    evidence_by_ref = _assert_source_evidence(
        account=account,
        research=research_input,
        evidence=frozen_evidence,
        now=now,
    )
    provider_endpoint = _assert_channel_input(
        account=account,
        channel=channel,
        evidence_by_ref=evidence_by_ref,
        now=now,
    )
    decision = evaluate_account_research(research_input)
    if decision.status != AccountDecisionStatus.ELIGIBLE:
        _fail(
            "SANDBOX_CHANNEL_ACCOUNT_NOT_ELIGIBLE",
            "all six account hard gates must PASS before a channel can become READY",
        )

    created = create_prospect_journey_from_decision(
        organization_id=organization_id,
        campaign_id=campaign.id,
        account=account,
        decision=decision,
        evidence=frozen_evidence,
        request_id=request_id,
    )
    journey = ProspectJourney.objects.select_for_update().get(
        id=created.journey_id,
        organization_id=organization_id,
        campaign_id=campaign.id,
    )
    if not _persisted_evidence_matches(journey, frozen_evidence):
        _fail(
            "SANDBOX_CHANNEL_IDEMPOTENCY_CONFLICT",
            "Campaign/account key was already materialized with different source evidence",
        )
    endpoints = list(ChannelEndpoint.objects.select_for_update().filter(journey=journey))
    if len(endpoints) > 1:
        _fail(
            "SANDBOX_CHANNEL_IDEMPOTENCY_CONFLICT",
            "Journey already owns multiple channel endpoints",
        )
    endpoint_created = False
    if endpoints:
        endpoint = endpoints[0]
        if not _endpoint_matches(
            endpoint,
            campaign=campaign,
            channel=channel,
            provider_endpoint=provider_endpoint,
        ):
            _fail(
                "SANDBOX_CHANNEL_IDEMPOTENCY_CONFLICT",
                "Journey channel endpoint differs from the frozen input",
            )
    else:
        endpoint = ChannelEndpoint.objects.create(
            organization_id=organization_id,
            execution_mode=ExecutionMode.SANDBOX,
            correlation_id=campaign.correlation_id,
            simulation=True,
            scenario_id=campaign.scenario_id,
            journey=journey,
            provider_binding_version=SMTP_PROVIDER_BINDING_VERSION,
            provider_scenario_ref=str(campaign.scenario_id),
            provider_endpoint_ref=channel.provider_endpoint_ref,
            endpoint_type=EndpointType.CORPORATE_EMAIL.value,
            normalized_endpoint=channel.normalized_endpoint,
            source_ref=channel.source_ref,
            authorization_basis=channel.authorization_basis.value,
            validation_version=SANDBOX_CHANNEL_VALIDATION_VERSION,
            status=ChannelEndpointStatus.VALID,
            reason_codes=[
                "SANDBOX_RECIPIENT_ALLOWLIST_VERIFIED",
                "CORPORATE_CHANNEL_SOURCE_LINKED",
            ],
            validated_at=channel.validated_at,
            valid_until=channel.valid_until,
            content_hash=provider_endpoint.content_hash,
        )
        endpoint_created = True
        AuditEvent.objects.create(
            organization_id=organization_id,
            execution_mode=ExecutionMode.SANDBOX,
            actor_type=ActorType.SYSTEM,
            actor_id="sandbox-channel-materializer",
            action="prospect_journey.sandbox_channel_validated",
            entity_type="ChannelEndpoint",
            entity_id=endpoint.id,
            before={},
            after={
                "journey_id": str(journey.id),
                "provider_binding_version": SMTP_PROVIDER_BINDING_VERSION,
                "source_ref": channel.source_ref,
                "status": ChannelEndpointStatus.VALID,
            },
            request_id=request_id,
        )

    if journey.status == JourneyStatus.ELIGIBLE:
        journey = transition_prospect_journey(
            organization_id=organization_id,
            journey_id=journey.id,
            expected_version=journey.version,
            target_status=JourneyStatus.CHANNEL_READY,
            reason_code=SANDBOX_CHANNEL_REASON_CODE,
            request_id=request_id,
        )
    elif journey.status not in _REPLAYABLE_STATUSES:
        _fail(
            "SANDBOX_CHANNEL_JOURNEY_STATE_INVALID",
            "Journey cannot accept or replay a CHANNEL_READY materialization",
        )

    if (
        any(
            model.objects.filter(journey=journey).exists()
            for model in (
                PersonalizedPageVersion,
                MessageVersion,
                PolicyDecisionRecord,
                DeliveryAttempt,
            )
        )
        and journey.status == JourneyStatus.CHANNEL_READY
    ):
        _fail(
            "SANDBOX_CHANNEL_UNEXPECTED_DOWNSTREAM_EFFECT",
            "fresh CHANNEL_READY materialization unexpectedly owns downstream objects",
        )
    return SandboxChannelMaterializationResult(
        journey_id=journey.id,
        journey_status=journey.status,
        channel_endpoint_id=endpoint.id,
        normalized_endpoint=endpoint.normalized_endpoint,
        journey_created=created.created,
        endpoint_created=endpoint_created,
        replayed=not created.created and not endpoint_created,
    )

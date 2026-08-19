import re

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

ROLE_BY_MODE = {
    "DRY_RUN": "showra_growth_dry_run",
    "SANDBOX": "showra_growth_sandbox",
    "LIVE": "showra_growth_live",
}
LIVE_ROLE = ROLE_BY_MODE["LIVE"]
LIVE_SHADOW_NETWORK_ROLE = "showra_growth_live_shadow_network"
LIVE_SHADOW_LEDGER_ROLE = "showra_growth_live_shadow_ledger"
LIVE_SHADOW_BROKER_ROLE = "showra_growth_live_shadow_broker"
LIVE_SHADOW_SPLIT_ROLES = (
    LIVE_SHADOW_NETWORK_ROLE,
    LIVE_SHADOW_LEDGER_ROLE,
)
LIVE_SHADOW_HARDENED_ROLES = (*LIVE_SHADOW_SPLIT_ROLES, LIVE_SHADOW_BROKER_ROLE)
ALLOWED_ROLES_BY_MODE = {
    "DRY_RUN": (ROLE_BY_MODE["DRY_RUN"],),
    "SANDBOX": (ROLE_BY_MODE["SANDBOX"],),
    "LIVE": (LIVE_ROLE, *LIVE_SHADOW_SPLIT_ROLES),
}

MODE_TABLES = (
    "audit_auditevent",
    "teams_growthmandate",
    "team_runtime_teamruntimebinding",
    "team_runtime_teamrun",
    "team_runtime_teamworkitem",
    "team_runtime_agentartifact",
    "team_runtime_artifactapplication",
    "team_runtime_teamevent",
    "team_runtime_memoryrecord",
    "team_runtime_runtimecommand",
    "team_runtime_runtimeinboxmessage",
    "team_runtime_runtimeoutboxmessage",
    "team_runtime_idempotencyrecord",
    "portfolio_simulationscenario",
    "portfolio_scenariomanifestitem",
    "portfolio_simulationoverride",
    "portfolio_portfoliosnapshot",
    "portfolio_portfoliosnapshotitem",
    "portfolio_productsnapshot",
    "portfolio_productpromotiongateresult",
    "portfolio_productpromotionassessment",
    "portfolio_productmarkethypothesis",
    "portfolio_opportunitybacklogitem",
    "experiments_marketexperiment",
    "experiments_graduationdecision",
    "experiments_growthprogram",
    "experiments_autopilotcampaign",
    "experiments_simulationclockcheckpoint",
    "journeys_prospectjourney",
    "journeys_evidenceobject",
    "journeys_gateresult",
    "journeys_scorecomponent",
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_messageversion",
    "journeys_smtpauditedmessagepayload",
    "journeys_smtpdeliveryledgerentry",
    "journeys_policydecisionrecord",
    "journeys_deliveryattempt",
    "journeys_engagementevent",
    "journeys_suppressionentry",
    "journeys_automationstoplatch",
    "journeys_followupschedule",
    "journeys_handoff",
    "journeys_airecommendation",
    "journeys_canonicalaccountqualificationsupplement",
    "journeys_controlledprivatepagecase",
    "journeys_controlledprivatepagepreviewversion",
    "journeys_controlledprivatepagedisableoutbox",
    "journeys_budgetreservation",
    "journeys_frequencyreservation",
    "journeys_campaigndeliveryauthorization",
)

# These rows intentionally use SANDBOX Journey lineage while performing a real,
# allowlisted mailbox side effect.  DRY_RUN/LIVE roles keep zero table
# privileges; their RLS policies exist only so the mode-table audit remains
# structurally complete.
SANDBOX_ONLY_TABLES = {
    "journeys_smtpauditedmessagepayload",
    "journeys_smtpdeliveryledgerentry",
}

# These tables are deliberately not ordinary three-mode tables. They are the
# append-mostly LIVE Shadow research ledger and must remain completely
# inaccessible to the DRY_RUN and SANDBOX worker roles.
LIVE_ONLY_TABLES = (
    "market_research_searchproviderbinding",
    "market_research_liveshadowstudy",
    "market_research_searchrun",
    "market_research_searchattempt",
    "market_research_searchpagereceipt",
    "market_research_searchcandidateobservation",
    "market_research_sourceevidencesnapshot",
    "market_research_legalentityidentity",
    "market_research_legalentityalias",
    "market_research_buyersignalobservation",
    "market_research_shadowqualificationdecision",
    "market_research_liveshadowstrategydecision",
    "market_research_qualificationevidencelink",
    "market_research_searchprovideradmission",
    "market_research_searchexecutiongrant",
    "market_research_sourcefetchattempt",
    "market_research_liveproviderquotawindow",
)

# Control-plane-issued one-time tenant capabilities and their consumption audit.
# Every Worker role has zero direct table access; the ledger may only execute
# the two fixed SECURITY DEFINER functions checked below.
LIVE_SHADOW_TENANT_CAPABILITY_TABLES = (
    "market_research_liveshadowtenantaccesslease",
    "market_research_liveshadowtenantaccessrevocation",
    "market_research_liveshadowtenantscopeaudit",
)
LIVE_SHADOW_EXACT_SCOPE_COMPLETION_TRIGGER = (
    "growth_exact_scope_completion_v1",
    "growth_validate_exact_scope_completion_v1",
)

# Migration 0012 creates these as broker-private dispatch state.  No Worker
# identity, including the broker login itself, may access the tables directly;
# broker writes are possible only through its three fixed SECURITY DEFINER RPCs.
LIVE_SHADOW_BROKER_PRIVATE_TABLES = (
    "market_research_searchnetworkdispatchauthorization",
    "market_research_searchnetworkdispatchenvelopebinding",
)

# Migration 0026 persists opaque source locator capabilities in control-plane
# private tables.  No Worker identity, including the broker login, may access
# these rows directly; redemption remains restricted to the fixed database
# capability path.  Keep this category separate from the exact two-table
# broker-private dispatch surface above.
LIVE_SHADOW_LOCATOR_PRIVATE_TABLES = (
    "market_research_encryptedsourcelocator",
    "market_research_sourcelocatorredemptiongrant",
    "market_research_sourcelocatorrevocation",
    "market_research_canonicalsourcefetchv2authoritypin",
    "market_research_cninfoissuerprofileattempt",
    "market_research_jiangsuofficialregistryattempt",
    "market_research_relatedentityobservationattempt",
    "market_research_legalentityidentityevidencebundle",
    "market_research_relatedtargetdiscoveryattempt",
    "market_research_qualificationrelatedentityevidencelink",
    "market_research_jiangsuregistryidentifierdiscoveryattempt",
    "market_research_relatedentityshortnamevalidationattempt",
    # Control-plane-private discovery receipts and the tenant source-admission
    # ledger.  Like locator capabilities, no Worker identity may read these
    # directly; the control plane owns them through its own private policy.
    "market_research_downstreammatchreceipt",
    "market_research_b2bdirectoryevidence",
    "market_research_websiteattributionevidence",
    "market_research_downstreamtargetdispatchintent",
    "market_research_researchsourceadmission",
)

LIVE_SHADOW_LOCATOR_PRIVATE_EXTRA_TRIGGERS = {
    "market_research_jiangsuofficialregistryattempt": {
        "market_jiangsu_registry_guard": (
            "growth_guard_jiangsu_registry_attempt_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_jiangsu_registry_identifier_lineage": (
            "growth_guard_jiangsu_registry_identifier_lineage_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_jiangsu_registry_reject_delete": (
            "growth_reject_jiangsu_registry_delete_v1",
            "BEFORE DELETE",
        ),
    },
    "market_research_jiangsuregistryidentifierdiscoveryattempt": {
        "market_jiangsu_identifier_guard": (
            "growth_guard_jiangsu_identifier_attempt_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_jiangsu_identifier_reject_delete": (
            "growth_reject_jiangsu_identifier_delete_v1",
            "BEFORE DELETE",
        ),
    },
    "market_research_relatedentityobservationattempt": {
        "market_related_entity_guard": (
            "growth_guard_related_entity_observation_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_entity_reject_delete": (
            "growth_reject_related_entity_delete_v1",
            "BEFORE DELETE",
        ),
        "market_related_short_name_observation_guard": (
            "growth_guard_related_short_name_observation_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_short_name_observation_triad": (
            "growth_validate_related_short_name_triad_v1",
            "AFTER INSERT OR UPDATE",
        ),
    },
    "market_research_relatedentityshortnamevalidationattempt": {
        "market_related_short_name_validation_guard": (
            "growth_guard_related_short_name_validation_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_short_name_validation_reject_delete": (
            "growth_reject_related_short_name_delete_v1",
            "BEFORE DELETE",
        ),
        "market_related_short_name_validation_triad": (
            "growth_validate_related_short_name_triad_v1",
            "AFTER INSERT OR UPDATE",
        ),
    },
    "market_research_relatedtargetdiscoveryattempt": {
        "market_related_target_discovery_guard": (
            "growth_guard_related_target_discovery_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_target_discovery_reject_delete": (
            "growth_reject_related_target_delete_v1",
            "BEFORE DELETE",
        ),
        "market_related_short_name_discovery_guard": (
            "growth_guard_related_short_name_discovery_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_related_short_name_discovery_triad": (
            "growth_validate_related_short_name_triad_v1",
            "AFTER INSERT OR UPDATE",
        ),
    },
    "market_research_qualificationrelatedentityevidencelink": {
        "market_qualification_related_evidence_guard": (
            "growth_guard_qualification_related_evidence_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_qualification_related_evidence_reject_delete": (
            "growth_reject_qualification_related_evidence_delete_v1",
            "BEFORE DELETE",
        ),
    },
}

# These LIVE pre-mandate materializations are control-plane truth, not Worker
# work ledgers.  Every Worker identity (including both LIVE Shadow split
# roles) must have zero table privileges.  Keeping this category separate is
# important: classifying them as ordinary mode-scoped rows would grant the
# LIVE Worker read/write access, while classifying them as LIVE Shadow ledger
# rows would grant the ledger role SELECT/INSERT.
CONTROL_PLANE_ONLY_TABLES = (
    "portfolio_livereadinessrun",
    "portfolio_liveportfoliosnapshot",
    "portfolio_liveportfoliosnapshotitem",
    "portfolio_liveproductsnapshot",
    "portfolio_liveproductpromotiongateresult",
    "portfolio_liveproductpromotionassessment",
)
CONTROL_PLANE_ONLY_POLICY_NAME = "growth_live_readiness_control_plane"
CONTROL_PLANE_ONLY_POLICY_EXPRESSION = (
    "execution_mode = 'LIVE' AND NOT simulation "
    "AND authorization_effect = 'NONE' "
    "AND organization_id = CASE "
    "WHEN current_setting('showra.organization_id', true) ~ "
    "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' "
    "THEN current_setting('showra.organization_id', true)::uuid "
    "ELSE NULL::uuid END"
)
RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION = (
    "execution_mode = 'LIVE' AND NOT simulation "
    "AND organization_id = CASE "
    "WHEN current_setting('showra.organization_id', true) ~ "
    "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' "
    "THEN current_setting('showra.organization_id', true)::uuid "
    "ELSE NULL::uuid END"
)
LIVE_SHADOW_LOCATOR_PRIVATE_POLICIES = {
    "market_research_relatedtargetdiscoveryattempt": {
        "name": "growth_related_target_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_qualificationrelatedentityevidencelink": {
        "name": "growth_qualification_related_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_jiangsuregistryidentifierdiscoveryattempt": {
        "name": "growth_jiangsu_identifier_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_relatedentityshortnamevalidationattempt": {
        "name": "growth_related_short_name_validation_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_downstreammatchreceipt": {
        "name": "growth_downstream_match_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_b2bdirectoryevidence": {
        "name": "growth_b2b_directory_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_websiteattributionevidence": {
        "name": "growth_website_attribution_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_downstreamtargetdispatchintent": {
        "name": "growth_downstream_dispatch_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
    "market_research_researchsourceadmission": {
        "name": "growth_research_source_admission_control_plane",
        "expression": RELATED_TARGET_CONTROL_PLANE_POLICY_EXPRESSION,
    },
}

LIVE_ONLY_TENANT_TABLES = tuple(
    table for table in LIVE_ONLY_TABLES if table != "market_research_liveproviderquotawindow"
)
LIVE_ONLY_CONTEXT_TABLES = tuple(
    table
    for table in LIVE_ONLY_TENANT_TABLES
    if table
    not in {
        "market_research_searchprovideradmission",
        "market_research_searchexecutiongrant",
    }
)
LIVE_ONLY_GLOBAL_QUOTA_TABLE = "market_research_liveproviderquotawindow"
LIVE_ONLY_POLICY_NAME = "growth_live_shadow_ledger_select"
LIVE_ONLY_NETWORK_READ_COLUMNS = {}
LIVE_ONLY_NETWORK_READ_TABLES = set(LIVE_ONLY_NETWORK_READ_COLUMNS)
LIVE_SHADOW_READ_PHASES_SQL = (
    "ARRAY['ATTEMPT_DISPATCH','ATTEMPT_FAILURE_SETTLE',"
    "'ATTEMPT_RECONCILE','ROUND_FINALIZE']::text[]"
)
LIVE_SHADOW_FAILURE_SETTLE_PHASES_SQL = "ARRAY['ATTEMPT_FAILURE_SETTLE']::text[]"
LIVE_ONLY_APPEND_ONLY_TABLES = tuple(
    table
    for table in LIVE_ONLY_TABLES
    if table
    not in {
        "market_research_liveshadowstudy",
        "market_research_searchrun",
        "market_research_searchattempt",
        "market_research_sourcefetchattempt",
        "market_research_searchcandidateobservation",
        "market_research_searchprovideradmission",
        "market_research_searchexecutiongrant",
        LIVE_ONLY_GLOBAL_QUOTA_TABLE,
    }
)
# Migration 0012 replaced the organization-wide ledger write surface with an
# exact-operation fence. Direct result ingest remains disabled; results must be
# tied to a DB-verifiable transfer receipt, so the Worker must have no direct
# INSERT privilege on any LIVE Shadow table.
LIVE_ONLY_LEDGER_INSERT_TABLES: set[str] = set()
LIVE_ONLY_UPDATE_COLUMNS = {
    "market_research_liveshadowstudy": {
        "reserved_cost_micros",
        "charged_cost_micros",
        "updated_at",
    },
    "market_research_searchattempt": {
        "status",
        "network_started_at",
        "completed_at",
        "quota_released_at",
        "charged_cost_micros",
        "error_code",
        "ledger_completed_at",
        "updated_at",
    },
    "market_research_sourcefetchattempt": {
        "status",
        "network_started_at",
        "completed_at",
        "ledger_completed_at",
        "charged_cost_micros",
        "error_code",
        "staged_result_ref",
        "staged_result_hash",
        "provider_receipt_payload_hash",
        "customer_side_effects",
        "updated_at",
    },
    LIVE_ONLY_GLOBAL_QUOTA_TABLE: {
        "reserved_request_count",
        "consumed_request_count",
        "reserved_cost_micros",
        "charged_cost_micros",
        "updated_at",
    },
}

LIVE_ONLY_SCOPE_TRIGGERS = {
    "market_research_liveshadowstudy": (
        "growth_market_research_study_scope",
        "growth_enforce_market_research_study_scope",
    ),
    "market_research_searchrun": (
        "growth_market_research_run_scope",
        "growth_enforce_market_research_run_scope",
    ),
    "market_research_searchpagereceipt": (
        "growth_market_research_page_scope",
        "growth_enforce_market_research_page_scope",
    ),
    "market_research_searchcandidateobservation": (
        "growth_market_research_candidate_scope",
        "growth_enforce_market_research_candidate_scope",
    ),
    "market_research_searchattempt": (
        "growth_market_research_attempt_scope",
        "growth_enforce_market_research_attempt_scope",
    ),
    "market_research_sourcefetchattempt": (
        "growth_market_research_fetch_scope",
        "growth_enforce_market_research_fetch_scope",
    ),
    "market_research_sourceevidencesnapshot": (
        "growth_market_research_evidence_scope",
        "growth_enforce_market_research_evidence_scope",
    ),
    "market_research_legalentityidentity": (
        "growth_market_research_entity_scope",
        "growth_enforce_market_research_entity_scope",
    ),
    "market_research_legalentityalias": (
        "growth_market_research_alias_scope",
        "growth_enforce_market_research_alias_scope",
    ),
    "market_research_buyersignalobservation": (
        "growth_market_research_signal_scope",
        "growth_enforce_market_research_signal_scope",
    ),
    "market_research_shadowqualificationdecision": (
        "growth_market_research_decision_scope",
        "growth_enforce_market_research_decision_scope",
    ),
    "market_research_liveshadowstrategydecision": (
        "growth_market_research_strategy_scope",
        "growth_enforce_market_research_strategy_scope",
    ),
    "market_research_qualificationevidencelink": (
        "growth_market_research_decision_evidence_scope",
        "growth_enforce_market_research_decision_evidence_scope",
    ),
    LIVE_ONLY_GLOBAL_QUOTA_TABLE: (
        "growth_market_research_quota_scope",
        "growth_enforce_market_research_quota_scope",
    ),
}

LIVE_ONLY_CANONICAL_HASH_TABLES = {
    "market_research_searchproviderbinding",
    "market_research_searchrun",
    "market_research_searchattempt",
    "market_research_sourcefetchattempt",
    "market_research_searchpagereceipt",
    "market_research_searchcandidateobservation",
    "market_research_sourceevidencesnapshot",
    "market_research_liveshadowstrategydecision",
}
LIVE_ONLY_EXTRA_TRIGGERS = {
    "market_research_liveshadowstudy": {
        "growth_market_research_study_accounting": (
            "growth_validate_market_research_study_accounting",
            "AFTER INSERT OR UPDATE",
        ),
        "market_study_multiround_authority_guard": (
            "growth_guard_study_multiround_authority_v3",
            "BEFORE INSERT OR UPDATE",
        ),
    },
    "market_research_sourcefetchattempt": {
        "growth_market_research_fetch_study_accounting": (
            "growth_validate_market_research_study_accounting",
            "AFTER INSERT OR UPDATE",
        ),
    },
    "market_research_sourceevidencesnapshot": {
        "market_source_evidence_text_span_guard": (
            "growth_guard_source_evidence_text_spans_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "market_registry_evidence_lineage_guard": (
            "growth_guard_registry_evidence_lineage_v1",
            "BEFORE INSERT OR UPDATE",
        ),
    },
    "market_research_searchattempt": {
        "growth_market_research_attempt_quota_accounting": (
            "growth_validate_market_research_quota_accounting",
            "AFTER INSERT OR UPDATE",
        ),
        "growth_market_research_attempt_study_accounting": (
            "growth_validate_market_research_study_accounting",
            "AFTER INSERT OR UPDATE",
        ),
        "growth_search_attempt_operation_contract_guard": (
            "growth_assert_search_attempt_operation_contract_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "growth_searchattempt_exact_phase_v1": (
            "growth_enforce_exact_search_attempt_phase_v1",
            "BEFORE UPDATE",
        ),
        "growth_network_dispatch_attempt_writer_v2": (
            "growth_enforce_network_dispatch_phase_writer_v2",
            "BEFORE INSERT OR UPDATE",
        ),
        "growth_network_dispatch_attempt_reverse_v2": (
            "growth_validate_network_dispatch_attempt_reverse_v2",
            "AFTER UPDATE",
        ),
    },
    LIVE_ONLY_GLOBAL_QUOTA_TABLE: {
        "growth_market_research_quota_accounting": (
            "growth_validate_market_research_quota_accounting",
            "AFTER INSERT OR UPDATE",
        ),
    },
    "market_research_shadowqualificationdecision": {
        "growth_market_research_canary_evidence": (
            "growth_validate_canary_candidate_evidence",
            "AFTER INSERT OR UPDATE",
        ),
    },
    "market_research_searchprovideradmission": {
        "growth_market_research_searchprovideradmission_production_v1": (
            "growth_enforce_search_provider_admission_v1",
            "BEFORE INSERT OR UPDATE",
        ),
    },
    "market_research_searchexecutiongrant": {
        "growth_market_research_searchexecutiongrant_production_v1": (
            "growth_enforce_search_execution_grant_v1",
            "BEFORE INSERT OR UPDATE",
        ),
        "growth_searchexecutiongrant_exact_phase_v1": (
            "growth_enforce_exact_search_grant_phase_v1",
            "BEFORE UPDATE",
        ),
        "growth_network_dispatch_grant_writer_v2": (
            "growth_enforce_network_dispatch_phase_writer_v2",
            "BEFORE INSERT OR UPDATE",
        ),
        "growth_network_dispatch_grant_reverse_v2": (
            "growth_validate_network_dispatch_grant_reverse_v2",
            "AFTER UPDATE",
        ),
    },
}

LIVE_ONLY_EXTRA_TRIGGERS["market_research_searchattempt"][
    "growth_market_research_searchattempt_production_v1"
] = (
    "growth_enforce_search_attempt_production_v1",
    "BEFORE INSERT OR UPDATE",
)

LIVE_SHADOW_LEDGER_LINEAGE_KINDS = {
    "portfolio_portfoliosnapshot": "PORTFOLIO_SNAPSHOT",
    "portfolio_productsnapshot": "PRODUCT_SNAPSHOT",
    "portfolio_productpromotionassessment": "ASSESSMENT",
    "portfolio_productmarkethypothesis": "HYPOTHESIS",
    "teams_growthmandate": "MANDATE",
    "team_runtime_teamruntimebinding": "RUNTIME_BINDING",
    "team_runtime_teamrun": "TEAM_RUN",
}
LIVE_SHADOW_LEDGER_LINEAGE_TABLES = set(LIVE_SHADOW_LEDGER_LINEAGE_KINDS)
LIVE_SHADOW_FORBIDDEN_JOURNEY_TABLES = {
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_deliveryattempt",
}

LIVE_ONLY_CONTEXT_TRIGGER = (
    "growth_market_research_live_context",
    "growth_enforce_market_research_live_context",
)
LIVE_ONLY_APPEND_ONLY_TRIGGER = (
    "growth_market_research_append_only",
    "growth_reject_market_research_update",
)
LIVE_ONLY_DELETE_TRIGGER = (
    "growth_market_research_reject_delete",
    "growth_reject_market_research_delete",
)
LIVE_ONLY_BINDING_ADMISSION_TRIGGER = (
    "growth_market_research_binding_admission",
    "growth_enforce_market_research_binding_admission",
)

SHARED_TABLES = (
    "organizations_organization",
    "organizations_membership",
    "teams_companygrowthteam",
    "portfolio_catalogorganizationlink",
    "portfolio_catalogportfoliosyncstate",
    "portfolio_catalogeventreceipt",
    "portfolio_portfolioreadmodel",
)

# The formal ProductTruth Activity runs under the ordinary LIVE mode role.  It
# may verify operator membership and consume the Celery-owned sync lease, but it
# cannot mutate either control-plane table.  Its additional write surface is
# limited to the mode-RLS-protected idempotency record, TeamRun snapshot pointer,
# and the formal SourceVerifier's PRODUCED -> ACCEPTED Artifact transition.
LIVE_PRODUCT_TRUTH_READ_TABLES = {
    "organizations_membership",
    "portfolio_catalogportfoliosyncstate",
    "team_runtime_idempotencyrecord",
}
LIVE_PRODUCT_TRUTH_INSERT_TABLES = {"team_runtime_idempotencyrecord"}
LIVE_PRODUCT_TRUTH_UPDATE_COLUMNS = {
    "team_runtime_agentartifact": {
        "status",
        "updated_at",
    },
    "team_runtime_idempotencyrecord": {
        "status",
        "target_entity_id",
        "result_ref",
        "error_code",
        "started_at",
        "completed_at",
        "expires_at",
        "updated_at",
    },
    "team_runtime_teamrun": {"portfolio_snapshot_id"},
}

READ_TABLES = {
    "audit_auditevent",
    "organizations_organization",
    "teams_companygrowthteam",
    "teams_growthmandate",
    "team_runtime_teamruntimebinding",
    "team_runtime_teamrun",
    "team_runtime_teamworkitem",
    "team_runtime_agentartifact",
    "team_runtime_artifactapplication",
    "team_runtime_memoryrecord",
    "team_runtime_teamevent",
    "team_runtime_runtimecommand",
    "portfolio_catalogorganizationlink",
    "portfolio_portfolioreadmodel",
    "portfolio_simulationscenario",
    "portfolio_scenariomanifestitem",
    "portfolio_simulationoverride",
    "portfolio_portfoliosnapshot",
    "portfolio_portfoliosnapshotitem",
    "portfolio_productsnapshot",
    "portfolio_productpromotiongateresult",
    "portfolio_productpromotionassessment",
    "portfolio_productmarkethypothesis",
    "portfolio_opportunitybacklogitem",
    "experiments_marketexperiment",
    "experiments_graduationdecision",
    "experiments_growthprogram",
    "experiments_autopilotcampaign",
    "experiments_simulationclockcheckpoint",
    "journeys_prospectjourney",
    "journeys_evidenceobject",
    "journeys_gateresult",
    "journeys_scorecomponent",
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_messageversion",
    "journeys_smtpauditedmessagepayload",
    "journeys_smtpdeliveryledgerentry",
    "journeys_policydecisionrecord",
    "journeys_deliveryattempt",
    "journeys_engagementevent",
    "journeys_suppressionentry",
    "journeys_automationstoplatch",
    "journeys_followupschedule",
    "journeys_handoff",
    "journeys_airecommendation",
    "journeys_canonicalaccountqualificationsupplement",
    "journeys_controlledprivatepagecase",
    "journeys_controlledprivatepagepreviewversion",
    "journeys_controlledprivatepagedisableoutbox",
    "journeys_budgetreservation",
    "journeys_frequencyreservation",
    "journeys_campaigndeliveryauthorization",
}

INSERT_TABLES = {
    "audit_auditevent",
    "team_runtime_agentartifact",
    "team_runtime_artifactapplication",
    "team_runtime_teamrun",
    "team_runtime_teamworkitem",
    "team_runtime_memoryrecord",
    "portfolio_portfoliosnapshot",
    "portfolio_portfoliosnapshotitem",
    "portfolio_productsnapshot",
    "portfolio_productpromotiongateresult",
    "portfolio_productpromotionassessment",
    "portfolio_productmarkethypothesis",
    "portfolio_opportunitybacklogitem",
    "experiments_marketexperiment",
    "experiments_graduationdecision",
    "experiments_growthprogram",
    "experiments_autopilotcampaign",
    "experiments_simulationclockcheckpoint",
    "journeys_prospectjourney",
    "journeys_evidenceobject",
    "journeys_gateresult",
    "journeys_scorecomponent",
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_messageversion",
    "journeys_smtpauditedmessagepayload",
    "journeys_smtpdeliveryledgerentry",
    "journeys_policydecisionrecord",
    "journeys_deliveryattempt",
    "journeys_engagementevent",
    "journeys_suppressionentry",
    "journeys_automationstoplatch",
    "journeys_followupschedule",
    "journeys_handoff",
    "journeys_airecommendation",
    "journeys_canonicalaccountqualificationsupplement",
    "journeys_controlledprivatepagecase",
    "journeys_controlledprivatepagepreviewversion",
    "journeys_controlledprivatepagedisableoutbox",
    "journeys_budgetreservation",
    "journeys_frequencyreservation",
    "journeys_campaigndeliveryauthorization",
}

UPDATE_COLUMNS = {
    "team_runtime_teamruntimebinding": {
        "observed_state",
        "last_heartbeat_at",
        "started_at",
        "stopped_at",
        "updated_at",
    },
    "team_runtime_teamrun": {
        "status",
        "outcome",
        "usage",
        "result_refs",
        "error_code",
        "recovery_count",
        "child_workflow_run_id",
        "deadline_at",
        "started_at",
        "completed_at",
        "updated_at",
    },
    "team_runtime_teamworkitem": {
        "status",
        "attempt_count",
        "output_artifact_ids",
        "error_code",
        "deadline_at",
        "not_before",
        "updated_at",
    },
    "team_runtime_memoryrecord": {
        "status",
        "updated_at",
    },
    "team_runtime_runtimecommand": {
        "status",
        "applied_at",
        "failed_at",
        "error_code",
        "error_details",
        "updated_at",
    },
    "portfolio_productmarkethypothesis": {
        "status",
        "selection_rationale",
        "stale_reason_codes",
        "updated_at",
    },
    "portfolio_opportunitybacklogitem": {
        "priority",
        "priority_reason_codes",
        "blocked_reason_codes",
        "next_review_at",
        "last_team_run_id",
        "updated_at",
    },
    "experiments_marketexperiment": {
        "status",
        "paused_from_status",
        "started_at",
        "completed_at",
        "statistics",
        "updated_at",
    },
    "experiments_growthprogram": {
        "status",
        "paused_from_status",
        "review_from_status",
        "last_validated_at",
        "retired_at",
        "statistics",
        "updated_at",
    },
    "experiments_autopilotcampaign": {
        "status",
        "started_at",
        "completed_at",
        "statistics",
        "updated_at",
    },
    "journeys_prospectjourney": {
        "account_profile",
        "evidence_refs",
        "account_gate_status",
        "account_match_score",
        "priority_band",
        "risks",
        "unknowns",
        "delivery_readiness",
        "outcome",
        "status",
        "version",
        "personalized_page_version_id",
        "latest_policy_decision_id",
        "latest_delivery_attempt_id",
        "latest_engagement_event_id",
        "followup_schedule_id",
        "handoff_id",
        "updated_at",
    },
    "journeys_channelendpoint": {
        "validation_version",
        "status",
        "reason_codes",
        "validated_at",
        "valid_until",
        "updated_at",
    },
    "journeys_personalizedpageversion": {
        "status",
        "ready_at",
        "disabled_at",
        "updated_at",
    },
    "journeys_messageversion": {
        "audit_reason_codes",
        "status",
        "audited_at",
        "updated_at",
    },
    "journeys_smtpdeliveryledgerentry": {
        "state",
        "delivery_id",
        "provider_receipt_ref",
        "result_document",
        "result_hash",
        "send_claimed_at",
        "terminal_at",
        "updated_at",
    },
    "journeys_policydecisionrecord": {
        "status",
        "invalidated_at",
        "updated_at",
    },
    "journeys_deliveryattempt": {
        "authorization_fence",
        "authorization_fence_version",
        "authorization_fence_document",
        "provider_delivery_ref",
        "provider_receipt_ref",
        "provider_receipt_hash",
        "status",
        "attempt_count",
        "error_code",
        "submitted_at",
        "completed_at",
        "updated_at",
    },
    "journeys_suppressionentry": {
        "status",
        "revoked_by_id",
        "revoked_at",
        "updated_at",
    },
    "journeys_followupschedule": {
        "completed_followups",
        "trigger_event_id",
        "stop_reason",
        "status",
        "updated_at",
    },
    "journeys_handoff": {
        "priority",
        "status",
        "assigned_to_id",
        "resolution_code",
        "recommended_action",
        "recommended_action_reason",
        "accepted_at",
        "resolved_at",
        "updated_at",
    },
    "journeys_airecommendation": {
        "status",
        "accepted_by_id",
        "accepted_at",
        "rejected_by_id",
        "rejected_at",
        "updated_at",
    },
    "journeys_budgetreservation": {
        "status",
        "committed_at",
        "released_at",
        "updated_at",
    },
    "journeys_frequencyreservation": {
        "status",
        "committed_at",
        "released_at",
        "updated_at",
    },
    "journeys_campaigndeliveryauthorization": {
        "status",
        "superseded_by_id",
        "revoked_at",
        "revoke_reason",
        "updated_at",
    },
    "journeys_controlledprivatepagepreviewversion": {
        "status",
        "ready_at",
        "disabled_at",
        "updated_at",
    },
    "journeys_controlledprivatepagedisableoutbox": {
        "status",
        "attempt_count",
        "next_attempt_at",
        "claimed_at",
        "completed_at",
        "last_error_code",
        "updated_at",
    },
}

ALL_TABLES = (
    *SHARED_TABLES,
    *MODE_TABLES,
    *LIVE_ONLY_TABLES,
    *LIVE_SHADOW_TENANT_CAPABILITY_TABLES,
    *LIVE_SHADOW_BROKER_PRIVATE_TABLES,
    *LIVE_SHADOW_LOCATOR_PRIVATE_TABLES,
    *CONTROL_PLANE_ONLY_TABLES,
)

POLICY_NAME_TEMPLATE_BY_TABLE = {
    "experiments_simulationclockcheckpoint": "growth_clock_mode_{mode}",
}


def mode_policy_name(*, table: str, mode: str) -> str:
    if table.startswith("journeys_"):
        return f"growth_journey_mode_{mode.lower()}"
    template = POLICY_NAME_TEMPLATE_BY_TABLE.get(table, "growth_mode_{mode}")
    return template.format(mode=mode.lower())


def expected_column_privileges(
    *,
    table: str,
    column: str,
    expected_role: str,
) -> dict[str, bool]:
    if table in (
        *CONTROL_PLANE_ONLY_TABLES,
        *LIVE_SHADOW_TENANT_CAPABILITY_TABLES,
        *LIVE_SHADOW_BROKER_PRIVATE_TABLES,
        *LIVE_SHADOW_LOCATOR_PRIVATE_TABLES,
    ):
        return {
            "SELECT": False,
            "INSERT": False,
            "UPDATE": False,
            "REFERENCES": False,
        }
    if table in LIVE_ONLY_TABLES:
        ledger_role = expected_role == LIVE_SHADOW_LEDGER_ROLE
        network_role = expected_role == LIVE_SHADOW_NETWORK_ROLE
        return {
            "SELECT": ledger_role
            or (network_role and column in LIVE_ONLY_NETWORK_READ_COLUMNS.get(table, set())),
            "INSERT": ledger_role and table in LIVE_ONLY_LEDGER_INSERT_TABLES,
            "UPDATE": ledger_role and column in LIVE_ONLY_UPDATE_COLUMNS.get(table, set()),
            "REFERENCES": False,
        }
    if expected_role in LIVE_SHADOW_SPLIT_ROLES:
        return {
            "SELECT": (
                expected_role == LIVE_SHADOW_LEDGER_ROLE
                and table in LIVE_SHADOW_LEDGER_LINEAGE_TABLES
            ),
            "INSERT": False,
            "UPDATE": False,
            "REFERENCES": False,
        }
    if table in SANDBOX_ONLY_TABLES:
        sandbox_role = expected_role == ROLE_BY_MODE["SANDBOX"]
        return {
            "SELECT": sandbox_role and table in READ_TABLES,
            "INSERT": sandbox_role and table in INSERT_TABLES,
            "UPDATE": sandbox_role and column in UPDATE_COLUMNS.get(table, set()),
            "REFERENCES": False,
        }
    live_product_truth_role = expected_role == LIVE_ROLE
    return {
        "SELECT": table in READ_TABLES
        or (live_product_truth_role and table in LIVE_PRODUCT_TRUTH_READ_TABLES),
        "INSERT": table in INSERT_TABLES
        or (live_product_truth_role and table in LIVE_PRODUCT_TRUTH_INSERT_TABLES),
        "UPDATE": column in UPDATE_COLUMNS.get(table, set())
        or (
            live_product_truth_role
            and column in LIVE_PRODUCT_TRUTH_UPDATE_COLUMNS.get(table, set())
        ),
        "REFERENCES": False,
    }


def live_only_expected_triggers(table: str) -> dict[str, tuple[str, str]]:
    expected = {
        LIVE_ONLY_DELETE_TRIGGER[0]: (LIVE_ONLY_DELETE_TRIGGER[1], "BEFORE DELETE"),
    }
    if table in LIVE_ONLY_CONTEXT_TABLES:
        expected[LIVE_ONLY_CONTEXT_TRIGGER[0]] = (
            LIVE_ONLY_CONTEXT_TRIGGER[1],
            "BEFORE INSERT OR UPDATE",
        )
    if table == "market_research_searchproviderbinding":
        expected[LIVE_ONLY_BINDING_ADMISSION_TRIGGER[0]] = (
            LIVE_ONLY_BINDING_ADMISSION_TRIGGER[1],
            "BEFORE INSERT OR UPDATE",
        )
    if table in LIVE_ONLY_APPEND_ONLY_TABLES:
        expected[LIVE_ONLY_APPEND_ONLY_TRIGGER[0]] = (
            LIVE_ONLY_APPEND_ONLY_TRIGGER[1],
            "BEFORE UPDATE",
        )
    scope_trigger = LIVE_ONLY_SCOPE_TRIGGERS.get(table)
    if scope_trigger is not None:
        expected[scope_trigger[0]] = (scope_trigger[1], "BEFORE INSERT OR UPDATE")
    if table in LIVE_ONLY_CANONICAL_HASH_TABLES:
        expected["growth_market_research_canonical_hash"] = (
            "growth_enforce_market_research_canonical_hash",
            "BEFORE INSERT OR UPDATE",
        )
    expected.update(LIVE_ONLY_EXTRA_TRIGGERS.get(table, {}))
    return expected


def canonical_live_only_policy_expression(expression: str | None) -> str:
    if expression is None:
        return ""
    normalized = re.sub(r"\s+", "", expression)
    normalized = normalized.replace("::text[]", "").replace("::text", "")
    return (
        normalized.replace("(", "").replace(")", "").replace('"', "").replace("public.", "").lower()
    )


def control_plane_only_expected_policy() -> dict[str, object]:
    expression = canonical_live_only_policy_expression(CONTROL_PLANE_ONLY_POLICY_EXPRESSION)
    return {
        "permissive": "PERMISSIVE",
        "roles": ("public",),
        "command": "ALL",
        "using": expression,
        "with_check": expression,
    }


def live_only_expected_policies() -> dict[tuple[str, str], dict[str, object]]:
    def parent_allowed(
        kind: str,
        id_sql: str,
        phases_sql: str = LIVE_SHADOW_READ_PHASES_SQL,
    ) -> str:
        return (
            "public.growth_live_shadow_operation_resource_allowed("
            f"'{kind}', organization_id, {id_sql}, {phases_sql})"
        )

    def global_allowed(
        kind: str,
        id_sql: str,
        phases_sql: str = LIVE_SHADOW_READ_PHASES_SQL,
    ) -> str:
        return (
            "public.growth_live_shadow_operation_resource_allowed("
            f"'{kind}', public.growth_live_shadow_organization_id(), "
            f"{id_sql}, {phases_sql})"
        )

    select_conditions = {
        "market_research_searchproviderbinding": parent_allowed("PROVIDER_BINDING", "id"),
        "market_research_liveshadowstudy": parent_allowed("STUDY", "id"),
        "market_research_searchrun": parent_allowed("SEARCH_RUN", "id"),
        "market_research_searchattempt": parent_allowed("RUN_ATTEMPT", "id"),
        "market_research_searchprovideradmission": parent_allowed("PROVIDER_ADMISSION", "id"),
        "market_research_searchexecutiongrant": parent_allowed(
            "SEARCH_ATTEMPT", "search_attempt_id"
        ),
        "market_research_searchpagereceipt": parent_allowed("RUN_ATTEMPT", "search_attempt_id"),
        "market_research_searchcandidateobservation": parent_allowed(
            "PAGE_RECEIPT", "page_receipt_id"
        ),
        "market_research_sourceevidencesnapshot": parent_allowed(
            "CANDIDATE", "candidate_observation_id"
        ),
        "market_research_sourcefetchattempt": parent_allowed(
            "CANDIDATE", "candidate_observation_id"
        ),
        "market_research_legalentityidentity": parent_allowed(
            "SOURCE_EVIDENCE", "verification_evidence_id"
        ),
        "market_research_legalentityalias": (
            parent_allowed("LEGAL_ENTITY", "legal_entity_id")
            + " AND "
            + parent_allowed("SOURCE_EVIDENCE", "source_evidence_id")
        ),
        "market_research_buyersignalobservation": (
            parent_allowed("CANDIDATE", "candidate_observation_id")
            + " AND "
            + parent_allowed("SOURCE_EVIDENCE", "source_evidence_id")
            + " AND "
            + parent_allowed("LEGAL_ENTITY", "legal_entity_id")
        ),
        "market_research_shadowqualificationdecision": (
            parent_allowed("SEARCH_RUN", "search_run_id")
            + " AND "
            + parent_allowed("LEGAL_ENTITY", "legal_entity_id")
            + " AND (buyer_signal_id IS NULL OR "
            + parent_allowed("BUYER_SIGNAL", "buyer_signal_id")
            + ")"
        ),
        "market_research_liveshadowstrategydecision": (
            parent_allowed("STUDY", "study_id")
            + " AND "
            + parent_allowed("SEARCH_RUN", "search_run_id")
        ),
        "market_research_qualificationevidencelink": (
            parent_allowed("QUALIFICATION_DECISION", "decision_id")
            + " AND "
            + parent_allowed("SOURCE_EVIDENCE", "evidence_snapshot_id")
        ),
        LIVE_ONLY_GLOBAL_QUOTA_TABLE: global_allowed("QUOTA_WINDOW", "id"),
    }
    update_conditions = {
        "market_research_liveshadowstudy": parent_allowed(
            "STUDY", "id", LIVE_SHADOW_FAILURE_SETTLE_PHASES_SQL
        ),
        "market_research_searchattempt": parent_allowed(
            "SEARCH_ATTEMPT", "id", LIVE_SHADOW_FAILURE_SETTLE_PHASES_SQL
        ),
        "market_research_sourcefetchattempt": parent_allowed(
            "CANDIDATE", "candidate_observation_id", LIVE_SHADOW_FAILURE_SETTLE_PHASES_SQL
        ),
        LIVE_ONLY_GLOBAL_QUOTA_TABLE: global_allowed(
            "QUOTA_WINDOW", "id", LIVE_SHADOW_FAILURE_SETTLE_PHASES_SQL
        ),
    }
    expected: dict[tuple[str, str], dict[str, object]] = {}
    for table in LIVE_ONLY_TABLES:
        select_condition = canonical_live_only_policy_expression(select_conditions[table])
        policies = {
            "growth_live_shadow_ledger_select": (
                (LIVE_SHADOW_LEDGER_ROLE,),
                "SELECT",
                select_condition,
                "",
            ),
        }
        if table in update_conditions:
            update_condition = canonical_live_only_policy_expression(update_conditions[table])
            policies["growth_live_shadow_ledger_update"] = (
                (LIVE_SHADOW_LEDGER_ROLE,),
                "UPDATE",
                update_condition,
                update_condition,
            )
        if table in LIVE_ONLY_NETWORK_READ_TABLES:
            policies["growth_live_shadow_network_select"] = (
                (LIVE_SHADOW_NETWORK_ROLE,),
                "SELECT",
                select_condition,
                "",
            )
        for name, (roles, command, using, with_check) in policies.items():
            expected[(table, name)] = {
                "permissive": "PERMISSIVE",
                "roles": roles,
                "command": command,
                "using": using,
                "with_check": with_check,
            }
    return expected


class BaseModeIsolationCommand(BaseCommand):
    def _assert_role_hardening(self, cursor, *, expected_role: str) -> None:
        cursor.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, "
            "rolreplication, rolbypassrls, rolcanlogin "
            "FROM pg_roles WHERE rolname = %s",
            [expected_role],
        )
        attributes = cursor.fetchone()
        if attributes != (False, False, False, False, False, False, True):
            raise CommandError(f"Growth mode role is not fail-closed: {expected_role}.")
        if expected_role in LIVE_SHADOW_HARDENED_ROLES:
            cursor.execute(
                "SELECT count(*) FROM pg_auth_members AS membership "
                "JOIN pg_roles AS member_role ON member_role.oid = membership.member "
                "WHERE member_role.rolname = %s",
                [expected_role],
            )
            if cursor.fetchone() != (0,):
                raise CommandError(
                    f"LIVE Shadow split role inherits another database role: {expected_role}."
                )

    def _assert_privilege_matrix(
        self,
        cursor,
        *,
        expected_role: str,
        tables=ALL_TABLES,
    ) -> None:
        for table in tables:
            cursor.execute(
                "SELECT column_name, "
                "has_column_privilege(%s, %s, column_name, 'SELECT'), "
                "has_column_privilege(%s, %s, column_name, 'INSERT'), "
                "has_column_privilege(%s, %s, column_name, 'UPDATE'), "
                "has_column_privilege(%s, %s, column_name, 'REFERENCES') "
                "FROM ("
                "SELECT attname AS column_name, attnum "
                "FROM pg_attribute "
                "WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped"
                ") AS table_columns ORDER BY attnum",
                [
                    expected_role,
                    table,
                    expected_role,
                    table,
                    expected_role,
                    table,
                    expected_role,
                    table,
                    table,
                ],
            )
            columns = cursor.fetchall()
            if not columns:
                raise CommandError(f"Growth isolation table is missing: {table}.")
            for column, can_select, can_insert, can_update, can_reference in columns:
                expected = expected_column_privileges(
                    table=table,
                    column=column,
                    expected_role=expected_role,
                )
                actual = {
                    "SELECT": can_select,
                    "INSERT": can_insert,
                    "UPDATE": can_update,
                    "REFERENCES": can_reference,
                }
                if actual != expected:
                    raise CommandError(
                        f"Growth mode privilege mismatch for {table}.{column}: "
                        f"expected={expected}, actual={actual}."
                    )
            for privilege in ("DELETE", "TRUNCATE", "TRIGGER"):
                cursor.execute(
                    "SELECT has_table_privilege(%s, %s, %s)",
                    [expected_role, table, privilege],
                )
                if cursor.fetchone()[0]:
                    raise CommandError(f"Growth mode role unexpectedly has {privilege} on {table}.")

    def _assert_live_only_role_contracts(self, cursor) -> None:
        live_only_roles = (*ROLE_BY_MODE.values(), *LIVE_SHADOW_SPLIT_ROLES)
        for role in live_only_roles:
            self._assert_role_hardening(cursor, expected_role=role)
            self._assert_privilege_matrix(
                cursor,
                expected_role=role,
                tables=LIVE_ONLY_TABLES,
            )
        # Broker B cannot see public application tables, so it is deliberately
        # absent from the table matrix below.  It must still pass the same
        # direct-login/no-membership role hardening as Network and Ledger.
        self._assert_role_hardening(cursor, expected_role=LIVE_SHADOW_BROKER_ROLE)
        for role in (*live_only_roles, LIVE_SHADOW_BROKER_ROLE):
            self._assert_privilege_matrix(
                cursor,
                expected_role=role,
                tables=LIVE_SHADOW_BROKER_PRIVATE_TABLES,
            )
        cursor.execute(
            "SELECT count(*) FROM pg_policies "
            "WHERE schemaname = current_schema() AND tablename = ANY(%s)",
            [list(LIVE_SHADOW_BROKER_PRIVATE_TABLES)],
        )
        if cursor.fetchone() != (0,):
            raise CommandError("LIVE Shadow broker-private tables unexpectedly have RLS policies.")
        split_role_audit_tables = tuple(
            sorted(LIVE_SHADOW_LEDGER_LINEAGE_TABLES | LIVE_SHADOW_FORBIDDEN_JOURNEY_TABLES)
        )
        for role in LIVE_SHADOW_SPLIT_ROLES:
            self._assert_privilege_matrix(
                cursor,
                expected_role=role,
                tables=split_role_audit_tables,
            )

    def _assert_live_shadow_tenant_capability_contracts(self, cursor) -> None:
        worker_roles = (*ROLE_BY_MODE.values(), *LIVE_SHADOW_SPLIT_ROLES)
        for role in worker_roles:
            self._assert_privilege_matrix(
                cursor,
                expected_role=role,
                tables=LIVE_SHADOW_TENANT_CAPABILITY_TABLES,
            )

        expected_trigger_functions = {
            "market_research_liveshadowtenantaccesslease": (
                "growth_enforce_live_shadow_tenant_lease_v1",
                "growth_liveshadowtenantaccesslease_insert_guard",
                "growth_liveshadowtenantaccesslease_append_only",
            ),
            "market_research_liveshadowtenantaccessrevocation": (
                "growth_enforce_live_shadow_tenant_revocation_v1",
                "growth_liveshadowtenantaccessrevocation_insert_guard",
                "growth_liveshadowtenantaccessrevocation_append_only",
            ),
            "market_research_liveshadowtenantscopeaudit": (
                "growth_enforce_live_shadow_tenant_scope_audit_v1",
                "growth_liveshadowtenantscopeaudit_insert_guard",
                "growth_liveshadowtenantscopeaudit_append_only",
            ),
        }
        for table, (
            insert_function,
            insert_trigger,
            mutation_trigger,
        ) in expected_trigger_functions.items():
            cursor.execute(
                "SELECT relation.relrowsecurity, pg_get_userbyid(relation.relowner) "
                "FROM pg_class AS relation WHERE relation.oid = %s::regclass",
                [table],
            )
            row = cursor.fetchone()
            if row is None or row[0] is not True or row[1] in worker_roles:
                raise CommandError(
                    f"LIVE Shadow tenant capability table is not protected: {table}."
                )
            cursor.execute(
                "SELECT count(*) FROM pg_policies "
                "WHERE schemaname = current_schema() AND tablename = %s",
                [table],
            )
            if cursor.fetchone() != (0,):
                raise CommandError(
                    f"LIVE Shadow tenant capability table unexpectedly has an RLS policy: {table}."
                )
            cursor.execute(
                "SELECT trg.tgname, proc.proname, pg_get_triggerdef(trg.oid, true) "
                "FROM pg_trigger AS trg "
                "JOIN pg_proc AS proc ON proc.oid = trg.tgfoid "
                "WHERE trg.tgrelid = %s::regclass AND NOT trg.tgisinternal "
                "ORDER BY trg.tgname",
                [table],
            )
            triggers = {
                name: (function, " ".join(definition.upper().split()))
                for name, function, definition in cursor.fetchall()
            }
            expected_names = {insert_trigger, mutation_trigger}
            if table == "market_research_liveshadowtenantscopeaudit":
                expected_names.add(LIVE_SHADOW_EXACT_SCOPE_COMPLETION_TRIGGER[0])
            if set(triggers) != expected_names:
                raise CommandError(
                    f"LIVE Shadow tenant capability trigger set mismatch for {table}."
                )
            if (
                triggers[insert_trigger][0] != insert_function
                or "BEFORE INSERT" not in triggers[insert_trigger][1]
                or triggers[mutation_trigger][0]
                != "growth_reject_live_shadow_tenant_capability_mutation"
                or "BEFORE UPDATE OR DELETE" not in triggers[mutation_trigger][1]
                and "BEFORE DELETE OR UPDATE" not in triggers[mutation_trigger][1]
            ):
                raise CommandError(
                    f"LIVE Shadow tenant capability trigger contract mismatch for {table}."
                )
            if table == "market_research_liveshadowtenantscopeaudit":
                completion_trigger = triggers[LIVE_SHADOW_EXACT_SCOPE_COMPLETION_TRIGGER[0]]
                if (
                    completion_trigger[0] != LIVE_SHADOW_EXACT_SCOPE_COMPLETION_TRIGGER[1]
                    or "AFTER INSERT" not in completion_trigger[1]
                    or "DEFERRABLE INITIALLY DEFERRED" not in completion_trigger[1]
                ):
                    raise CommandError(
                        "LIVE Shadow exact scope completion trigger contract mismatch."
                    )

        functions = {
            "growth_live_shadow_begin_scope": "text, text, text, text, text",
            "growth_live_shadow_organization_id": "",
        }
        for function_name, arguments in functions.items():
            signature = f"public.{function_name}({arguments})"
            cursor.execute(
                "SELECT proc.prosecdef, proc.proconfig, pg_get_functiondef(proc.oid), "
                "EXISTS (SELECT 1 FROM aclexplode(COALESCE("
                "proc.proacl, acldefault('f', proc.proowner))) AS acl "
                "WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'), "
                "has_function_privilege(%s, proc.oid, 'EXECUTE'), "
                "has_function_privilege(%s, proc.oid, 'EXECUTE') "
                "FROM pg_proc AS proc "
                "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
                "WHERE namespace.nspname = 'public' AND proc.oid = %s::regprocedure",
                [LIVE_SHADOW_LEDGER_ROLE, LIVE_SHADOW_NETWORK_ROLE, signature],
            )
            row = cursor.fetchone()
            if row is None:
                raise CommandError(
                    f"LIVE Shadow tenant capability function is missing: {signature}."
                )
            (
                security_definer,
                settings,
                definition,
                public_execute,
                ledger_execute,
                network_execute,
            ) = row
            normalized_settings = set(settings or ())
            if (
                security_definer is not True
                or "search_path=pg_catalog, public" not in normalized_settings
                or public_execute
                or not ledger_execute
                or network_execute
            ):
                raise CommandError(
                    f"LIVE Shadow tenant capability function privilege mismatch: {signature}."
                )
            if function_name == "growth_live_shadow_organization_id" and (
                "showra.organization_id" in definition
                or "growth_live_shadow_operation_context" not in definition
            ):
                raise CommandError("LIVE Shadow organization scope still trusts a caller GUC.")

    def _assert_live_worker_monotonic_clock_capability(self, cursor) -> None:
        signature = "public.growth_live_shadow_monotonic_now()"
        denied_roles = (
            ROLE_BY_MODE["DRY_RUN"],
            ROLE_BY_MODE["SANDBOX"],
            LIVE_SHADOW_NETWORK_ROLE,
            LIVE_SHADOW_LEDGER_ROLE,
            LIVE_SHADOW_BROKER_ROLE,
        )
        cursor.execute(
            "SELECT proc.prosecdef, proc.proconfig, "
            "EXISTS (SELECT 1 FROM aclexplode(COALESCE("
            "proc.proacl, acldefault('f', proc.proowner))) AS acl "
            "WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'), "
            "has_function_privilege(%s, proc.oid, 'EXECUTE'), "
            "ARRAY(SELECT has_function_privilege(role_name, proc.oid, 'EXECUTE') "
            "FROM unnest(%s::text[]) AS role_name ORDER BY role_name) "
            "FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' AND proc.oid = %s::regprocedure",
            [LIVE_ROLE, list(denied_roles), signature],
        )
        row = cursor.fetchone()
        if row is None:
            raise CommandError("LIVE monotonic clock capability function is missing.")
        security_definer, settings, public_execute, live_execute, denied_execute = row
        if (
            security_definer is not True
            or set(settings or ()) != {"search_path=pg_catalog, public", "row_security=off"}
            or public_execute
            or not live_execute
            or any(denied_execute)
        ):
            raise CommandError("LIVE monotonic clock capability privilege mismatch.")

    def _assert_live_worker_exact_preparation_capability(self, cursor) -> None:
        signature = "public.growth_live_exact_preparation_provider_rows_absent_v1(uuid, uuid, uuid)"
        denied_roles = (
            ROLE_BY_MODE["DRY_RUN"],
            ROLE_BY_MODE["SANDBOX"],
            LIVE_SHADOW_NETWORK_ROLE,
            LIVE_SHADOW_LEDGER_ROLE,
            LIVE_SHADOW_BROKER_ROLE,
        )
        cursor.execute(
            "SELECT proc.prosecdef, proc.proconfig, proc.provolatile, proc.proparallel, "
            "pg_get_functiondef(proc.oid), pg_get_userbyid(proc.proowner), "
            "EXISTS (SELECT 1 FROM aclexplode(COALESCE("
            "proc.proacl, acldefault('f', proc.proowner))) AS acl "
            "WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'), "
            "has_function_privilege(%s, proc.oid, 'EXECUTE'), "
            "ARRAY(SELECT has_function_privilege(role_name, proc.oid, 'EXECUTE') "
            "FROM unnest(%s::text[]) AS role_name ORDER BY role_name), "
            "ARRAY(SELECT role.rolname FROM aclexplode(COALESCE("
            "proc.proacl, acldefault('f', proc.proowner))) AS acl "
            "JOIN pg_roles AS role ON role.oid = acl.grantee "
            "WHERE acl.privilege_type = 'EXECUTE' ORDER BY role.rolname) "
            "FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' AND proc.oid = %s::regprocedure",
            [LIVE_ROLE, list(denied_roles), signature],
        )
        row = cursor.fetchone()
        if row is None:
            raise CommandError("LIVE exact-preparation absence capability is missing.")
        (
            security_definer,
            settings,
            volatility,
            parallel_safety,
            definition,
            owner_name,
            public_execute,
            live_execute,
            denied_execute,
            explicit_execute_roles,
        ) = row
        required_fragments = (
            "team_runtime_teamrun",
            "team_runtime_teamruntimebinding",
            "teams_growthmandate",
            "market_research_searchrun",
            "market_research_sourcefetchattempt",
            "SESSION_USER::text <> 'showra_growth_live'",
            "invoker_role <> 'showra_growth_live'",
            "binding.organization_id = p_organization_id",
            "binding.mandate_id = p_mandate_id",
            "binding.scenario_id IS NULL",
            "binding.execution_profile = 'LIVE_SHADOW'",
            "team_run.organization_id = p_organization_id",
            "team_run.mandate_id = p_mandate_id",
            "team_run.runtime_binding_id = target_binding_id",
            "team_run.team_id = binding.team_id",
            "team_run.team_id = mandate.company_growth_team_id",
            "binding.team_id = mandate.company_growth_team_id",
            "team_run.scenario_id IS NULL",
            "team_run.status = 'RUNNING'",
            "team_run.mandate_version = mandate.version",
            "mandate.organization_id = p_organization_id",
            "binding.mandate_version = mandate.version",
            "search_run.mandate_id = p_mandate_id",
            "fetch_search_run.mandate_id = p_mandate_id",
        )
        if (
            security_definer is not True
            or set(settings or ()) != {"search_path=pg_catalog", "row_security=off"}
            or volatility != "v"
            or parallel_safety != "u"
            or any(fragment not in definition for fragment in required_fragments)
            or definition.count("FOR UPDATE") != 2
            or public_execute
            or not live_execute
            or any(denied_execute)
            or owner_name in {*denied_roles, LIVE_ROLE}
            or set(explicit_execute_roles or ()) != {owner_name, LIVE_ROLE}
        ):
            raise CommandError("LIVE exact-preparation absence capability contract mismatch.")
        cursor.execute(
            "SELECT runtime_binding_column.attnotnull, EXISTS ("
            "SELECT 1 FROM pg_constraint AS constraint_row "
            "WHERE constraint_row.contype = 'f' "
            "AND constraint_row.convalidated "
            "AND constraint_row.conrelid = "
            "'public.market_research_searchrun'::regclass "
            "AND constraint_row.confrelid = "
            "'public.team_runtime_teamruntimebinding'::regclass "
            "AND constraint_row.conkey = ARRAY[runtime_binding_column.attnum]::smallint[] "
            "AND constraint_row.confkey = ARRAY[binding_id_column.attnum]::smallint[]"
            ") FROM pg_attribute AS runtime_binding_column "
            "JOIN pg_attribute AS binding_id_column ON "
            "binding_id_column.attrelid = "
            "'public.team_runtime_teamruntimebinding'::regclass "
            "AND binding_id_column.attname = 'id' "
            "AND NOT binding_id_column.attisdropped "
            "WHERE runtime_binding_column.attrelid = "
            "'public.market_research_searchrun'::regclass "
            "AND runtime_binding_column.attname = 'runtime_binding_id' "
            "AND NOT runtime_binding_column.attisdropped",
        )
        if cursor.fetchone() != (True, True):
            raise CommandError("LIVE exact-preparation absence capability lock authority drifted.")

    def _assert_live_shadow_locator_private_contracts(self, cursor) -> None:
        worker_roles = (
            *ROLE_BY_MODE.values(),
            *LIVE_SHADOW_SPLIT_ROLES,
            LIVE_SHADOW_BROKER_ROLE,
        )
        for role in worker_roles:
            self._assert_role_hardening(cursor, expected_role=role)
            self._assert_privilege_matrix(
                cursor,
                expected_role=role,
                tables=LIVE_SHADOW_LOCATOR_PRIVATE_TABLES,
            )
        for table, expected in LIVE_SHADOW_LOCATOR_PRIVATE_EXTRA_TRIGGERS.items():
            cursor.execute(
                "SELECT trg.tgname, function_namespace.nspname, proc.proname, "
                "trg.tgenabled, pg_get_triggerdef(trg.oid, true) "
                "FROM pg_trigger AS trg "
                "JOIN pg_class AS relation ON relation.oid = trg.tgrelid "
                "JOIN pg_namespace AS table_namespace "
                "ON table_namespace.oid = relation.relnamespace "
                "JOIN pg_proc AS proc ON proc.oid = trg.tgfoid "
                "JOIN pg_namespace AS function_namespace "
                "ON function_namespace.oid = proc.pronamespace "
                "WHERE trg.tgrelid = %s::regclass "
                "AND table_namespace.nspname = current_schema() "
                "AND NOT trg.tgisinternal ORDER BY trg.tgname",
                [table],
            )
            rows = cursor.fetchall()
            if len(rows) != len(expected) or {row[0] for row in rows} != set(expected):
                raise CommandError(f"LIVE Shadow private trigger set mismatch for {table}.")
            for name, function_schema, function, enabled, definition in rows:
                expected_function, expected_event = expected[name]
                normalized_definition = " ".join(definition.upper().split())
                if (
                    function_schema != "public"
                    or function != expected_function
                    or enabled != "O"
                    or expected_event not in normalized_definition
                    or "FOR EACH ROW" not in normalized_definition
                ):
                    raise CommandError(f"LIVE Shadow private trigger mismatch for {table}.{name}.")
        private_guard_fragments = {
            "growth_guard_jiangsu_identifier_attempt_v1": (
                "NEW.authority_hash <> public.growth_canonical_sha256",
                "public.growth_jsonb_object_length(NEW.authority_document) <> 17",
                "NEW.operation_key <> 'jiangsu-identifier:'",
                "NEW.request_nonce <> public.growth_canonical_sha256",
                "discovery.result_hash = public.growth_canonical_sha256",
                "discovery.lineage_hash = public.growth_canonical_sha256",
                "profile.result_hash = public.growth_canonical_sha256",
                "NEW.request_hash <> public.growth_canonical_sha256",
                "NEW.identifier_document_hash <> public.growth_canonical_sha256",
                "NEW.provider_receipt_payload_hash <> public.growth_canonical_sha256",
                "NEW.result_hash <> public.growth_canonical_sha256",
            ),
            "growth_guard_jiangsu_registry_identifier_lineage_v1": (
                "market_research_jiangsuregistryidentifierdiscoveryattempt",
                "identifier.status = 'SUCCEEDED'",
                "identifier.target_candidate_observation_id =",
                "identifier.target_profile_attempt_id =",
                "identifier.result_hash = public.growth_canonical_sha256",
                "identifier.result_document ->> 'registration_identifier' =",
                "'OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY'",
            ),
            "growth_guard_related_short_name_validation_v1": (
                "NEW.predicted_observation_result_hash <>",
                "public.growth_canonical_sha256(expected_observation)",
                "NEW.target_query_hash <> public.growth_canonical_sha256",
                "NEW.related_target_authority_hash <>",
                "NEW.authority_hash <> public.growth_canonical_sha256",
                "profile.result_document ->> 'security_short_name' = target_text",
                "OLD.status = 'PROFILE_VERIFIED' AND NEW.status = 'SUCCEEDED'",
                "Short-name validation immutable preclaim changed",
            ),
            "growth_guard_related_short_name_observation_v1": (
                "validation.predicted_observation_id = NEW.id",
                "validation_row.predicted_observation_result_hash <> NEW.result_hash",
                "NEW.target_name_kind <> 'DISCLOSED_NAME'",
            ),
            "growth_guard_related_short_name_discovery_v1": (
                "validation.predicted_related_target_discovery_id = NEW.id",
                "validation.related_target_authority_hash = NEW.authority_hash",
                "validation.target_profile_attempt_id = NEW.target_profile_attempt_id",
            ),
            "growth_validate_related_short_name_triad_v1": (
                "validation_row.status = 'SUCCEEDED'",
                "discovery_row.short_name_validation_attempt_id <> validation_row.id",
                "Short-name fact/discovery committed without final validation",
            ),
        }
        for function_name, fragments in private_guard_fragments.items():
            cursor.execute(
                "SELECT pg_get_functiondef(proc.oid) FROM pg_proc AS proc "
                "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
                "WHERE namespace.nspname = 'public' AND proc.proname = %s "
                "AND proc.pronargs = 0",
                [function_name],
            )
            row = cursor.fetchone()
            definition = " ".join((row[0] if row else "").split())
            if any(fragment not in definition for fragment in fragments):
                raise CommandError(f"LIVE Shadow private guard body mismatch for {function_name}.")
        for table, expected in LIVE_SHADOW_LOCATOR_PRIVATE_POLICIES.items():
            cursor.execute(
                "SELECT relation.relrowsecurity, relation.relforcerowsecurity, "
                "pg_get_userbyid(relation.relowner) FROM pg_class AS relation "
                "WHERE relation.oid = %s::regclass",
                [table],
            )
            row = cursor.fetchone()
            if row is None or row[0] is not True or row[1] is not True or row[2] in worker_roles:
                raise CommandError(f"LIVE Shadow private RLS/owner mismatch for {table}.")
            owner = row[2]
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'SELECT'), "
                "has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE')",
                [owner, table, owner, table, owner, table, owner, table],
            )
            if cursor.fetchone() != (True, True, True, True):
                raise CommandError(
                    f"LIVE Shadow private control-plane owner privilege mismatch for {table}."
                )
            cursor.execute(
                "SELECT policyname, permissive, roles, cmd, qual, with_check "
                "FROM pg_policies WHERE schemaname = current_schema() "
                "AND tablename = %s",
                [table],
            )
            policies = cursor.fetchall()
            if len(policies) != 1:
                raise CommandError(f"LIVE Shadow private policy set mismatch for {table}.")
            name, permissive, roles, command, using, with_check = policies[0]
            normalized_roles = (roles,) if isinstance(roles, str) else tuple(roles)
            expected_expression = canonical_live_only_policy_expression(str(expected["expression"]))
            if (
                name != expected["name"]
                or permissive != "PERMISSIVE"
                or normalized_roles != ("public",)
                or command != "ALL"
                or canonical_live_only_policy_expression(using) != expected_expression
                or canonical_live_only_policy_expression(with_check) != expected_expression
            ):
                raise CommandError(f"LIVE Shadow private tenant policy mismatch for {table}.")

    def _assert_control_plane_only_contracts(self, cursor, *, current_user: str) -> None:
        worker_roles = (*ROLE_BY_MODE.values(), *LIVE_SHADOW_SPLIT_ROLES)
        for role in worker_roles:
            self._assert_role_hardening(cursor, expected_role=role)
            self._assert_privilege_matrix(
                cursor,
                expected_role=role,
                tables=CONTROL_PLANE_ONLY_TABLES,
            )

        cursor.execute(
            "SELECT tablename, policyname, permissive, roles, cmd, qual, with_check "
            "FROM pg_policies WHERE schemaname = current_schema() "
            "AND tablename = ANY(%s) ORDER BY tablename, policyname",
            [list(CONTROL_PLANE_ONLY_TABLES)],
        )
        rows = cursor.fetchall()
        if len(rows) != len(CONTROL_PLANE_ONLY_TABLES):
            raise CommandError("LIVE readiness control-plane RLS policy set is not exact.")
        expected_policy = control_plane_only_expected_policy()
        for table, name, permissive, roles, command, using, with_check in rows:
            normalized_roles = (roles,) if isinstance(roles, str) else tuple(roles)
            actual = {
                "permissive": permissive,
                "roles": normalized_roles,
                "command": command,
                "using": canonical_live_only_policy_expression(using),
                "with_check": canonical_live_only_policy_expression(with_check),
            }
            if name != CONTROL_PLANE_ONLY_POLICY_NAME or actual != expected_policy:
                raise CommandError(f"LIVE readiness control-plane RLS policy mismatch for {table}.")

        for table in CONTROL_PLANE_ONLY_TABLES:
            cursor.execute(
                "SELECT relation.relrowsecurity, pg_get_userbyid(relation.relowner) "
                "FROM pg_class AS relation WHERE relation.oid = %s::regclass",
                [table],
            )
            row = cursor.fetchone()
            if row is None or row[0] is not True or row[1] in worker_roles:
                raise CommandError(
                    f"LIVE readiness control-plane RLS/owner is not fail-closed for {table}."
                )
            cursor.execute("SELECT row_security_active(%s::regclass)", [table])
            if cursor.fetchone()[0] is not True:
                raise CommandError(f"RLS is not active for {table} under {current_user}.")

    def _assert_live_only_policies(self, cursor) -> None:
        cursor.execute(
            "SELECT tablename, policyname, permissive, roles, cmd, qual, with_check "
            "FROM pg_policies WHERE schemaname = current_schema() "
            "AND tablename = ANY(%s) ORDER BY tablename, policyname",
            [list(LIVE_ONLY_TABLES)],
        )
        policies = cursor.fetchall()
        expected = live_only_expected_policies()
        actual: dict[tuple[str, str], dict[str, object]] = {}
        for table, name, permissive, roles, command, using, with_check in policies:
            normalized_roles = (roles,) if isinstance(roles, str) else tuple(roles)
            key = (table, name)
            if key in actual:
                raise CommandError(f"Duplicate LIVE-only market research RLS policy: {key}.")
            actual[key] = {
                "permissive": permissive,
                "roles": normalized_roles,
                "command": command,
                "using": canonical_live_only_policy_expression(using),
                "with_check": canonical_live_only_policy_expression(with_check),
            }
        if actual != expected:
            raise CommandError(
                "LIVE-only market research RLS policy set is not exact: "
                f"expected={expected}, actual={actual}."
            )

    def _assert_live_only_triggers(self, cursor) -> None:
        for table in LIVE_ONLY_TABLES:
            cursor.execute(
                "SELECT trg.tgname, function_namespace.nspname, proc.proname, "
                "trg.tgenabled, pg_get_triggerdef(trg.oid, true) "
                "FROM pg_trigger AS trg "
                "JOIN pg_class AS relation ON relation.oid = trg.tgrelid "
                "JOIN pg_namespace AS table_namespace "
                "ON table_namespace.oid = relation.relnamespace "
                "JOIN pg_proc AS proc ON proc.oid = trg.tgfoid "
                "JOIN pg_namespace AS function_namespace "
                "ON function_namespace.oid = proc.pronamespace "
                "WHERE trg.tgrelid = %s::regclass "
                "AND table_namespace.nspname = current_schema() "
                "AND NOT trg.tgisinternal ORDER BY trg.tgname",
                [table],
            )
            rows = cursor.fetchall()
            expected = live_only_expected_triggers(table)
            actual_names = {row[0] for row in rows}
            if len(rows) != len(actual_names) or actual_names != set(expected):
                raise CommandError(
                    f"LIVE-only market research trigger set mismatch for {table}: "
                    f"expected={sorted(expected)}, actual={sorted(actual_names)}."
                )
            for name, function_schema, function, enabled, definition in rows:
                expected_function, expected_event = expected[name]
                normalized_definition = " ".join(definition.upper().split())
                if (
                    function_schema != "public"
                    or function != expected_function
                    or enabled != "O"
                    or expected_event not in normalized_definition
                    or "FOR EACH ROW" not in normalized_definition
                ):
                    raise CommandError(
                        f"LIVE-only market research trigger mismatch for {table}.{name}."
                    )
        cursor.execute(
            "SELECT proc.prosecdef, proc.proconfig, pg_get_functiondef(proc.oid), "
            "pg_get_userbyid(proc.proowner), "
            "EXISTS (SELECT 1 FROM aclexplode(COALESCE("
            "proc.proacl, acldefault('f', proc.proowner))) AS acl "
            "WHERE acl.grantee = 0 AND acl.privilege_type = 'EXECUTE'), "
            "ARRAY(SELECT role.rolname FROM aclexplode(COALESCE("
            "proc.proacl, acldefault('f', proc.proowner))) AS acl "
            "JOIN pg_roles AS role ON role.oid = acl.grantee "
            "WHERE acl.privilege_type = 'EXECUTE' ORDER BY role.rolname) "
            "FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' "
            "AND proc.oid = "
            "'public.growth_guard_study_multiround_authority_v3()'::regprocedure"
        )
        row = cursor.fetchone()
        if row is None:
            raise CommandError("LIVE-only Study QueryPlan authority guard is missing.")
        (
            security_definer,
            settings,
            definition,
            owner_name,
            public_execute,
            explicit_execute_roles,
        ) = row
        normalized_guard = " ".join(definition.split())
        guard_fragments = (
            "growth_jsonb_object_length(authority) = 46",
            "growth_jsonb_object_length(authority) = 48",
            "live-shadow-research-scope-v1",
            "live-shadow-research-scope-v2",
            "approved_query_plan_scope_document",
            "approved_query_plan_scope_hash",
            "'query_plan_ref'",
            "'query_plan_hash'",
            "'product_terms'",
            "'application_terms'",
            "'published_after'",
            "'published_before'",
            "'query_plan_ref', NEW.research_scope_document -> 'query_plan_ref'",
            "'query_plan_hash', NEW.research_scope_document -> 'query_plan_hash'",
            "'product_terms', NEW.research_scope_document -> 'product_terms'",
            "'application_terms', NEW.research_scope_document -> 'application_terms'",
            "'published_after', NEW.research_scope_document -> 'published_after'",
            "'published_before', NEW.research_scope_document -> 'published_before'",
            "public.growth_canonical_sha256( authority -> 'approved_query_plan_scope_document' )",
        )
        worker_roles = {*ROLE_BY_MODE.values(), *LIVE_SHADOW_HARDENED_ROLES}
        if (
            security_definer
            or set(settings or ()) != {"search_path=pg_catalog, public"}
            or owner_name in worker_roles
            or public_execute
            or set(explicit_execute_roles) != {owner_name}
            or any(fragment not in normalized_guard for fragment in guard_fragments)
            or normalized_guard.count("growth_jsonb_object_length(authority) = 46") != 1
            or normalized_guard.count("growth_jsonb_object_length(authority) = 48") != 1
            or "growth_jsonb_object_length(authority) <> 46" in normalized_guard
        ):
            raise CommandError("LIVE-only Study QueryPlan authority guard contract mismatch.")

        cursor.execute(
            "SELECT proc.proname, pg_get_functiondef(proc.oid) "
            "FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' "
            "AND proc.proname = ANY(%s) AND proc.pronargs = 0",
            [
                [
                    "growth_enforce_market_research_study_scope",
                    "growth_enforce_market_research_run_scope",
                ]
            ],
        )
        query_plan_scope_functions = dict(cursor.fetchall())
        study_definition = " ".join(
            query_plan_scope_functions.get("growth_enforce_market_research_study_scope", "").split()
        )
        run_definition = " ".join(
            query_plan_scope_functions.get("growth_enforce_market_research_run_scope", "").split()
        )
        if any(
            fragment not in study_definition
            for fragment in (
                "live-shadow-research-scope-v2",
                "approved_query_plan_scope_document",
                "approved_query_plan_scope_hash",
                "published_after",
                "published_before",
            )
        ) or any(
            fragment not in run_definition
            for fragment in (
                "live-shadow-research-scope-v2",
                "NEW.query_document ->> 'published_after' = "
                "study.research_scope_document ->> 'published_after'",
                "NEW.query_document ->> 'published_before' = "
                "study.research_scope_document ->> 'published_before'",
            )
        ):
            raise CommandError("LIVE-only QueryPlan Study/SearchRun scope contract mismatch.")
        cursor.execute(
            "SELECT pg_get_functiondef(proc.oid) FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' "
            "AND proc.proname = 'growth_enforce_market_research_page_scope' "
            "AND proc.pronargs = 0"
        )
        row = cursor.fetchone()
        definition = row[0] if row else ""
        if (
            definition.count("public.growth_live_shadow_monotonic_now()") != 1
            or "clock_timestamp()" in definition
            or "statement_timestamp()" in definition
            or "NEW.provider_receipt_verified_at > logical_now_value" not in definition
            or "NEW.provider_receipt_verified_at < logical_now_value - interval '5 minutes'"
            not in definition
        ):
            raise CommandError(
                "LIVE-only SearchPageReceipt trigger does not use one logical DB clock."
            )
        cursor.execute(
            "SELECT pg_get_functiondef(proc.oid) FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' "
            "AND proc.proname = 'growth_enforce_market_research_candidate_scope' "
            "AND proc.pronargs = 0"
        )
        row = cursor.fetchone()
        definition = row[0] if row else ""
        normalized_definition = " ".join(definition.split())
        required_related_target_identity_fragments = (
            "related_target_identity_resolution boolean := false",
            "OLD.resolved_identity_id IS NULL",
            "NEW.resolved_identity_id IS NOT NULL",
            "candidate_run_status = 'COMPLETED'",
            "market_research_relatedtargetdiscoveryattempt",
            "market_research_cninfoissuerprofileattempt",
            "market_research_jiangsuofficialregistryattempt",
            "market_research_sourceevidencesnapshot",
            "market_research_legalentityidentity",
            "discovery.lineage_hash = public.growth_canonical_sha256",
            "discovery.result_hash = public.growth_canonical_sha256",
            "profile.result_hash = public.growth_canonical_sha256",
            "registry.result_hash = public.growth_canonical_sha256",
            "snapshot.receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY'",
            "registry.request_document ->> 'registration_identifier'",
            "profile.result_document ->> 'allowlisted_profile_hash' = "
            "public.growth_canonical_sha256",
            "snapshot.snapshot_hash = public.growth_canonical_sha256",
            "entity.identity_hash = public.growth_canonical_sha256",
            "target_run.query_contract_version = 'live-related-target-search-query-v1'",
            "run.status = 'RUNNING' OR related_target_identity_resolution",
        )
        if (
            any(
                fragment not in normalized_definition
                for fragment in required_related_target_identity_fragments
            )
            or "current_setting(" in normalized_definition
        ):
            raise CommandError(
                "LIVE-only Candidate trigger lacks the exact related-target identity closure."
            )

    def _assert_live_only_rls(self, cursor, *, current_user: str) -> None:
        for table in LIVE_ONLY_TABLES:
            cursor.execute(
                "SELECT relation.relrowsecurity, pg_get_userbyid(relation.relowner) "
                "FROM pg_class AS relation WHERE relation.oid = %s::regclass",
                [table],
            )
            row = cursor.fetchone()
            worker_roles = {*ROLE_BY_MODE.values(), *LIVE_SHADOW_SPLIT_ROLES}
            if row is None or row[0] is not True or row[1] in worker_roles:
                raise CommandError(
                    f"LIVE-only market research RLS/owner is not fail-closed for {table}."
                )
            cursor.execute("SELECT row_security_active(%s::regclass)", [table])
            if cursor.fetchone()[0] is not True:
                raise CommandError(f"RLS is not active for {table} under {current_user}.")
            readable = current_user == LIVE_SHADOW_LEDGER_ROLE or (
                current_user == LIVE_SHADOW_NETWORK_ROLE and table in LIVE_ONLY_NETWORK_READ_TABLES
            )
            if readable:
                table_sql = connection.ops.quote_name(table)
                cursor.execute(
                    f"SELECT COUNT(*) FROM {table_sql} WHERE execution_mode <> 'LIVE' OR simulation"
                )
                if cursor.fetchone()[0] != 0:
                    raise CommandError(f"Non-LIVE rows are visible in {table}.")

    def _assert_live_shadow_lineage_policies(self, cursor) -> None:
        policy_name = "growth_live_shadow_ledger_lineage_select"
        policy_tables = LIVE_SHADOW_LEDGER_LINEAGE_TABLES
        cursor.execute(
            "SELECT tablename, policyname, permissive, roles, cmd, qual, with_check "
            "FROM pg_policies WHERE schemaname = current_schema() "
            "AND tablename = ANY(%s) "
            "AND (%s = ANY(roles) OR 'public' = ANY(roles)) "
            "ORDER BY tablename, policyname",
            [sorted(policy_tables), LIVE_SHADOW_LEDGER_ROLE],
        )
        rows = cursor.fetchall()
        if len(rows) != len(policy_tables) or {row[0] for row in rows} != policy_tables:
            raise CommandError("LIVE Shadow ledger lineage RLS policy set is not exact.")
        for table, actual_policy, permissive, roles, command, using, with_check in rows:
            normalized_roles = (roles,) if isinstance(roles, str) else tuple(roles)
            expression = canonical_live_only_policy_expression(using)
            expected_expression = canonical_live_only_policy_expression(
                "public.growth_live_shadow_operation_resource_allowed("
                f"'{LIVE_SHADOW_LEDGER_LINEAGE_KINDS[table]}', organization_id, id, "
                f"{LIVE_SHADOW_READ_PHASES_SQL})"
            )
            if (
                actual_policy != policy_name
                or permissive != "PERMISSIVE"
                or normalized_roles != (LIVE_SHADOW_LEDGER_ROLE,)
                or command != "SELECT"
                or with_check is not None
                or expression != expected_expression
            ):
                raise CommandError(f"LIVE Shadow ledger lineage policy mismatch for {table}.")


class Command(BaseModeIsolationCommand):
    help = "Verify that the current Growth Worker database identity is mode-scoped by RLS."

    def add_arguments(self, parser):
        parser.add_argument(
            "--expected-mode",
            required=True,
            choices=list(ROLE_BY_MODE),
        )
        parser.add_argument("--expected-role", required=True)

    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError("Growth mode isolation requires PostgreSQL.")
        expected_mode = options["expected_mode"]
        expected_role = options["expected_role"]
        if expected_role not in ALLOWED_ROLES_BY_MODE[expected_mode]:
            raise CommandError(
                f"Growth mode/role mismatch: {expected_mode} allows "
                f"{', '.join(ALLOWED_ROLES_BY_MODE[expected_mode])}."
            )
        quote = connection.ops.quote_name

        with connection.cursor() as cursor:
            cursor.execute("SELECT current_user")
            current_user = cursor.fetchone()[0]
            if current_user != expected_role:
                raise CommandError(
                    f"Worker database role mismatch: expected {expected_role}, got {current_user}."
                )
            self._assert_role_hardening(cursor, expected_role=expected_role)
            self._assert_privilege_matrix(cursor, expected_role=expected_role)
            self._assert_live_only_role_contracts(cursor)
            self._assert_live_shadow_tenant_capability_contracts(cursor)
            self._assert_live_worker_monotonic_clock_capability(cursor)
            self._assert_live_worker_exact_preparation_capability(cursor)
            self._assert_live_shadow_locator_private_contracts(cursor)
            self._assert_control_plane_only_contracts(cursor, current_user=current_user)
            self._assert_live_only_policies(cursor)
            self._assert_live_only_triggers(cursor)
            self._assert_live_only_rls(cursor, current_user=current_user)
            self._assert_live_shadow_lineage_policies(cursor)

            if expected_role not in LIVE_SHADOW_SPLIT_ROLES:
                expected_policies = {
                    table: mode_policy_name(table=table, mode=expected_mode)
                    for table in MODE_TABLES
                }
                cursor.execute(
                    "SELECT tablename, policyname FROM pg_policies "
                    "WHERE schemaname = current_schema() "
                    "AND policyname = ANY(%s) AND %s = ANY(roles)",
                    [sorted(set(expected_policies.values())), expected_role],
                )
                policies = set(cursor.fetchall())
                missing_policies = sorted(
                    table
                    for table in MODE_TABLES
                    if (table, expected_policies[table]) not in policies
                )
                if missing_policies:
                    raise CommandError(
                        "Growth mode RLS policies are missing: " + ", ".join(missing_policies)
                    )

            for table in MODE_TABLES:
                table_sql = quote(table)
                cursor.execute("SELECT row_security_active(%s::regclass)", [table])
                if cursor.fetchone()[0] is not True:
                    raise CommandError(f"RLS is not active for {table} under {current_user}.")
                if (
                    (
                        table not in READ_TABLES
                        and not (
                            expected_role == LIVE_ROLE and table in LIVE_PRODUCT_TRUTH_READ_TABLES
                        )
                    )
                    or expected_role in LIVE_SHADOW_SPLIT_ROLES
                    or (table in SANDBOX_ONLY_TABLES and expected_role != ROLE_BY_MODE["SANDBOX"])
                ):
                    continue
                cursor.execute(
                    f"SELECT COUNT(*) FROM {table_sql} WHERE execution_mode <> %s",
                    [expected_mode],
                )
                if cursor.fetchone()[0] != 0:
                    raise CommandError(f"Cross-mode rows are visible in {table}.")

        self.stdout.write(
            self.style.SUCCESS(
                f"Growth mode isolation verified: role={current_user}, mode={expected_mode}."
            )
        )

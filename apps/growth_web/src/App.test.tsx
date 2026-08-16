import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import App from "./App";
import { clearGrowthSession, type PersonalizedPageVersion } from "./api";

const scenarioId = "d932182d-a5ac-52a8-a159-ec71ef12312c";
const experimentId = "11111111-1111-4111-8111-111111111111";
const campaignId = "22222222-2222-4222-8222-222222222222";
const programId = "66666666-6666-4666-8666-666666666666";
const programCampaignId = "77777777-7777-4777-8777-777777777777";
const sentJourneyId = "33333333-3333-4333-8333-333333333333";
const reviewJourneyId = "44444444-4444-4444-8444-444444444444";
const engagedJourneyId = "55555555-5555-4555-8555-555555555555";
const liveJourneyId = "88888888-8888-4888-8888-888888888888";
const livePageId = "99999999-9999-4999-8999-999999999999";
const originalViewportWidth = window.innerWidth;

const selectedHypothesis = {
  id: "hypothesis-1",
  product_snapshot_id: "product-snapshot-1",
  application_scenario: "无刷电钻传动",
  downstream_industry: "电动工具",
  target_account_type: "OEM整机厂",
  geographic_region: "CN-JS",
  preferred_channel: "CORPORATE_EMAIL",
  value_proposition: "DFM 与量产降本",
  conversion_action: "上传图纸",
  supporting_evidence: [{ ref: "catalog-claim-1" }],
  unknowns: [{ code: "CUSTOMER_DRAWING_PENDING" }],
  risks: [],
  product_market_score: "88.000",
  score_version: "product-market-score-v1",
  selection_rationale: { reason_codes: ["DIRECT_PROCUREMENT_CHAIN", "READY_PRODUCT"] },
  confidence: "0.9000",
  status: "SELECTED",
  content_hash: `sha256:${"a".repeat(64)}`,
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function page<T>(results: T[]) {
  return {
    count: results.length,
    limit: 100,
    returned_count: results.length,
    next_cursor: null,
    results,
  };
}

function journey(id: string, overrides: Record<string, unknown>) {
  return {
    id,
    campaign_id: campaignId,
    mandate_id: "mandate-1",
    mandate_version: 1,
    hypothesis_id: "hypothesis-1",
    product_snapshot_id: "product-snapshot-1",
    runtime_binding_id: "binding-1",
    activation_epoch: 1,
    binding_generation: 1,
    execution_mode: "DRY_RUN",
    simulation: true,
    scenario_id: scenarioId,
    normalized_account_key: `account-${id.slice(0, 4)}`,
    legal_entity_key: `legal-${id.slice(0, 4)}`,
    account_profile: { company_name: `企业 ${id.slice(0, 4)}` },
    account_type: "OEM整机厂",
    account_gate_status: "PASS",
    account_match_score: "82.000",
    priority_band: "A",
    risks: [],
    unknowns: [],
    delivery_readiness: "READY",
    personalized_page_version_id: "page-1",
    latest_policy_decision_id: "policy-1",
    latest_delivery_attempt_id: "delivery-1",
    latest_engagement_event_id: null,
    followup_schedule_id: null,
    handoff_id: null,
    outcome: "",
    status: "SENT",
    version: 1,
    created_at: "2026-08-06T02:00:00Z",
    updated_at: "2026-08-06T03:00:00Z",
    ...overrides,
  };
}

function growthMandate(overrides: Record<string, unknown> = {}) {
  return {
    id: "mandate-1",
    company_growth_team_id: "team-1",
    execution_mode: "DRY_RUN",
    portfolio_scope: { mode: "ALL_READY" },
    allowed_product_ids: null,
    excluded_product_ids: ["catalog-product-blocked"],
    allowed_regions: ["CN-JS"],
    blocked_regions: ["US-CA"],
    blocked_industries: ["MILITARY"],
    allowed_account_types: ["OEM整机厂"],
    allowed_channels: ["CORPORATE_EMAIL"],
    daily_delivery_limit: 10,
    total_budget: "500.00",
    budget_period: "EXPERIMENT",
    max_followups: 1,
    allowed_claim_policy: { claims: "APPROVED_ONLY" },
    handoff_rules: { quote: true },
    allow_auto_create_experiment: true,
    allow_auto_promote: false,
    max_active_experiments: 1,
    max_active_programs: 1,
    experiment_budget_cap: "100.00",
    program_budget_cap: "400.00",
    effective_from: "2026-08-06T00:00:00Z",
    expires_at: "2026-09-06T00:00:00Z",
    status: "ACTIVE",
    version: 1,
    supersedes_id: null,
    activated_at: "2026-08-06T00:00:00Z",
    created_at: "2026-08-06T00:00:00Z",
    updated_at: "2026-08-06T00:00:00Z",
    ...overrides,
  };
}

function liveResearchMandate(overrides: Record<string, unknown> = {}) {
  return growthMandate({
    id: "live-mandate-1",
    execution_mode: "LIVE",
    portfolio_scope: {
      research_only: true,
      customer_side_effects: false,
      source_fetch: false,
      page_publish: false,
    },
    allowed_product_ids: ["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"],
    allowed_channels: [],
    daily_delivery_limit: 0,
    total_budget: "20.00",
    max_followups: 0,
    allow_auto_create_experiment: false,
    allow_auto_promote: false,
    max_active_experiments: 0,
    max_active_programs: 0,
    experiment_budget_cap: "0.00",
    program_budget_cap: "0.00",
    status: "DRAFT",
    version: 1,
    activated_at: null,
    created_at: "2026-08-07T00:00:00Z",
    updated_at: "2026-08-07T00:00:00Z",
    ...overrides,
  });
}

function successfulApiFetch() {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input.toString(), "http://growth.test");
    const path = url.pathname;

    if (path.endsWith("/organizations")) {
      return jsonResponse([
        {
          id: "org-1",
          name: "SINTERA 粉末冶金",
          slug: "sintera-slice2",
          type: "SUPPLIER",
          status: "ACTIVE",
          created_at: "2026-08-06T00:00:00Z",
          updated_at: "2026-08-06T00:00:00Z",
        },
      ]);
    }
    if (path.endsWith("/context")) {
      expect(new Headers(init?.headers).get("X-Organization-ID")).toBe("org-1");
      return jsonResponse({
        organization: {
          id: "org-1",
          name: "SINTERA 粉末冶金",
          slug: "sintera-slice2",
          type: "SUPPLIER",
          status: "ACTIVE",
          created_at: "2026-08-06T00:00:00Z",
          updated_at: "2026-08-06T00:00:00Z",
        },
        membership: {
          id: "membership-1",
          organization_id: "org-1",
          user_id: 1,
          email: "owner@sintera-pm.example",
          role: "ORG_ADMIN",
          is_active: true,
        },
      });
    }
    if (path.endsWith("/health/live")) {
      return jsonResponse({ status: "ok", service: "showra-growth-api", phase: "Slice 3" });
    }
    if (path.endsWith("/simulation-scenarios")) {
      return jsonResponse(
        page([
          {
            id: scenarioId,
            name: "SINTERA Journey 演练",
            version: 1,
            execution_mode: "DRY_RUN",
            execution_profile: "OFFLINE_REPLAY",
            seed: 2026080603,
            expected_product_count: 50,
            manifest_item_count: 50,
            simulation_override_count: 12,
            clock_origin: "2026-08-06T01:00:00Z",
            content_hash: `sha256:${"b".repeat(64)}`,
            status: "ACTIVE",
          },
        ]),
      );
    }
    if (path.endsWith("/portfolio/dashboard")) {
      return jsonResponse({
        scope: { execution_mode: "DRY_RUN", simulation: true, scenario_id: scenarioId },
        catalog_sync: {
          contract_version: "1.0",
          indexed_product_count: 50,
          last_event_cursor: 55,
          status: "IDLE",
          last_synced_at: "2026-08-06T01:00:00Z",
          last_error_code: "",
        },
        scenario: {
          id: scenarioId,
          name: "SINTERA Journey 演练",
          version: 1,
          execution_mode: "DRY_RUN",
          execution_profile: "OFFLINE_REPLAY",
          seed: 2026080603,
          expected_product_count: 50,
          manifest_item_count: 50,
          simulation_override_count: 12,
          clock_origin: "2026-08-06T01:00:00Z",
          content_hash: `sha256:${"b".repeat(64)}`,
          status: "ACTIVE",
        },
        latest_portfolio_snapshot: {
          id: "snapshot-12345678",
          team_run_id: "run-1",
          indexed_product_count: 50,
          content_hash: `sha256:${"c".repeat(64)}`,
          created_at: "2026-08-06T02:00:00Z",
        },
        product_classification: {
          product_count: 50,
          evaluated_product_count: 50,
          unevaluated_product_count: 0,
          detail_loaded_product_count: 12,
          by_category: [],
          by_readiness: [
            { status: "READY", count: 6 },
            { status: "REVIEW_REQUIRED", count: 6 },
            { status: "NOT_READY", count: 38 },
          ],
        },
        hypothesis_count: 6,
        opportunity_backlog_count: 1,
        selected_hypothesis: selectedHypothesis,
      });
    }
    if (path.endsWith("/opportunity-backlog")) {
      return jsonResponse(
        page([
          {
            id: "backlog-1",
            hypothesis_id: "hypothesis-1",
            hypothesis: selectedHypothesis,
            priority: 88,
            priority_reason_codes: ["SELECTED"],
            blocked_reason_codes: [],
            last_team_run_id: "run-1",
          },
        ]),
      );
    }
    if (path.endsWith("/company-growth-teams/current/runtime")) {
      return jsonResponse({
        team: {
          id: "team-1",
          organization_id: "org-1",
          status: "ACTIVE",
          active_runtime_binding_id: "binding-1",
          agent_roster_version: "company-growth-roster-v1",
          last_event_cursor: 8,
          last_team_run_id: "run-1",
          last_progress_at: "2026-08-06T03:00:00Z",
          next_wake_at: null,
          pause_reason: null,
          degraded_reason: null,
          version: 4,
          created_at: "2026-08-06T00:00:00Z",
          updated_at: "2026-08-06T03:00:00Z",
        },
        runtime_binding: {
          id: "binding-1",
          team_id: "team-1",
          execution_mode: "DRY_RUN",
          execution_profile: "OFFLINE_REPLAY",
          simulation: true,
          scenario_id: scenarioId,
          scenario_version: 1,
          activation_epoch: 1,
          mandate_id: "mandate-1",
          mandate_version: 1,
          generation: 2,
          desired_state: "RUNNING",
          observed_state: "RUNNING",
          last_domain_revision: 12,
          last_heartbeat_at: "2026-08-06T03:00:00Z",
          started_at: "2026-08-06T01:00:00Z",
          stopped_at: null,
          created_at: "2026-08-06T01:00:00Z",
          updated_at: "2026-08-06T03:00:00Z",
        },
      });
    }
    if (path.endsWith("/growth-mandates")) {
      return jsonResponse([growthMandate()]);
    }
    if (path.endsWith("/team-runs")) {
      return jsonResponse([
        {
          id: "run-1",
          runtime_binding_id: "binding-1",
          execution_mode: "DRY_RUN",
          simulation: true,
          scenario_id: scenarioId,
          trigger_type: "MARKET_EXPERIMENT",
          trigger_event_id: null,
          mandate_id: "mandate-1",
          mandate_version: 1,
          portfolio_snapshot_id: "snapshot-12345678",
          limits: {},
          status: "COMPLETED",
          outcome: "PROGRESSED",
          usage: { external_side_effect_count: 0, initial_delivery_count: 6 },
          recovery_count: 1,
          result_refs: {},
          error_code: null,
          deadline_at: "2026-08-06T04:00:00Z",
          started_at: "2026-08-06T01:00:00Z",
          completed_at: "2026-08-06T03:00:00Z",
          created_at: "2026-08-06T01:00:00Z",
          updated_at: "2026-08-06T03:00:00Z",
        },
      ]);
    }
    if (path.endsWith("/team-memory-records")) {
      expect(url.searchParams.get("execution_mode")).toBe("DRY_RUN");
      expect(url.searchParams.get("scenario_id")).toBe(scenarioId);
      return jsonResponse([
        {
          id: "memory-1",
          execution_mode: "DRY_RUN",
          simulation: true,
          scenario_id: scenarioId,
          scope_type: "GROWTH_PROGRAM",
          scope_id: programId,
          memory_type: "VALIDATED_PROGRAM_PLAYBOOK",
          content_hash: `sha256:${"e".repeat(64)}`,
          epistemic_classification: "SUPPORTED_INFERENCE",
          source_refs: [{ ref: `graduation-decision:${experimentId}` }],
          source_artifact_id: null,
          status: "ACTIVE",
          confidence: "0.8",
          valid_from: "2026-08-06T03:00:00Z",
          expires_at: "2026-09-05T03:00:00Z",
          supersedes_id: null,
          created_by_role: "ExperimentManager",
          version: 1,
          created_at: "2026-08-06T03:00:00Z",
          updated_at: "2026-08-06T03:00:00Z",
        },
      ]);
    }
    if (path.endsWith("/team-runs/run-1/work-items")) {
      return jsonResponse([
        {
          id: "work-1",
          team_run_id: "run-1",
          assigned_role: "AccountResearcher",
          work_type: "ACCOUNT_RESEARCH",
          subject_type: "CAMPAIGN",
          subject_id: campaignId,
          status: "SUCCEEDED",
          attempt_count: 1,
          output_artifact_ids: ["artifact-1"],
          agent_definition_version: "v1",
          prompt_version: "v1",
          model_snapshot: "test-model",
          toolset_version: "v1",
          error_code: null,
          created_at: "2026-08-06T01:00:00Z",
          updated_at: "2026-08-06T02:00:00Z",
        },
        {
          id: "work-2",
          team_run_id: "run-1",
          assigned_role: "EngagementAgent",
          work_type: "ENGAGEMENT_DECISION",
          subject_type: "CAMPAIGN",
          subject_id: campaignId,
          status: "SUCCEEDED",
          attempt_count: 1,
          output_artifact_ids: ["artifact-2"],
          agent_definition_version: "v1",
          prompt_version: "v1",
          model_snapshot: "test-model",
          toolset_version: "v1",
          error_code: null,
          created_at: "2026-08-06T02:00:00Z",
          updated_at: "2026-08-06T03:00:00Z",
        },
      ]);
    }
    if (path.includes("/team-work-items/") && path.endsWith("/artifacts")) {
      const isFirst = path.includes("work-1");
      return jsonResponse([
        {
          id: isFirst ? "artifact-1" : "artifact-2",
          team_run_id: "run-1",
          work_item_id: isFirst ? "work-1" : "work-2",
          producer_role: isFirst ? "AccountResearcher" : "EngagementAgent",
          artifact_type: isFirst ? "AccountResearchArtifact" : "HandoffProposal",
          schema_version: "v1",
          epistemic_classification: "SUPPORTED_INFERENCE",
          status: "ACCEPTED",
          reason_codes: [],
          content_hash: `sha256:${"d".repeat(64)}`,
          created_at: "2026-08-06T03:00:00Z",
        },
      ]);
    }
    if (path.endsWith("/market-experiments")) {
      return jsonResponse(
        page([
          {
            id: experimentId,
            mandate_id: "mandate-1",
            mandate_version: 1,
            hypothesis_id: "hypothesis-1",
            product_snapshot_id: "product-snapshot-1",
            runtime_binding_id: "binding-1",
            activation_epoch: 1,
            binding_generation: 2,
            execution_mode: "DRY_RUN",
            simulation: true,
            scenario_id: scenarioId,
            version: 1,
            experiment_budget: "100.00",
            target_sample_size: 8,
            daily_delivery_limit: 10,
            success_criteria: {},
            stop_conditions: {},
            status: "PROMOTED",
            statistics: {},
            started_at: "2026-08-06T01:00:00Z",
            evaluation_due_at: "2026-08-10T01:00:00Z",
            completed_at: "2026-08-09T01:00:00Z",
            created_at: "2026-08-06T01:00:00Z",
            updated_at: "2026-08-06T03:00:00Z",
          },
        ]),
      );
    }
    if (path.endsWith(`/market-experiments/${experimentId}/graduation-decision`)) {
      return jsonResponse({
        id: "graduation-1",
        experiment_id: experimentId,
        mandate_id: "mandate-1",
        mandate_version: 1,
        hypothesis_id: "hypothesis-1",
        execution_mode: "DRY_RUN",
        simulation: true,
        scenario_id: scenarioId,
        correlation_id: "correlation-1",
        decision: "PROMOTE",
        reason_codes: ["GRADUATION_GATES_PASSED"],
        evidence_summary: {
          distinct_delivered_account_count: 6,
          qualified_business_outcome_count: 2,
        },
        risk_metrics: { complaint_count: 0 },
        unit_economics: { basis: "DRY_RUN_SIMULATION_BUDGET_MECHANISM" },
        recommendation_artifact_id: null,
        decided_by: "RULE",
        policy_version: "graduation-policy-v1",
        policy_input_hash: `sha256:${"f".repeat(64)}`,
        policy_output_hash: `sha256:${"1".repeat(64)}`,
        decision_version: 1,
        supersedes_id: null,
        decision_at: "2026-08-09T01:00:00Z",
        evidence_ref_count: 42,
        result_ref_count: 3,
        created_at: "2026-08-09T01:00:00Z",
      });
    }
    if (path.endsWith("/growth-programs")) {
      return jsonResponse(
        page([
          {
            id: programId,
            organization_id: "org-1",
            team_id: "team-1",
            mandate_id: "mandate-1",
            mandate_version: 1,
            source_experiment_id: experimentId,
            hypothesis_id: "hypothesis-1",
            product_snapshot_id: "product-snapshot-1",
            runtime_binding_id: "binding-1",
            activation_epoch: 1,
            binding_generation: 2,
            execution_mode: "DRY_RUN",
            simulation: true,
            scenario_id: scenarioId,
            correlation_id: "correlation-1",
            version: 1,
            program_budget_cap: "400.00",
            daily_delivery_limit: 10,
            max_active_campaigns: 1,
            status: "RAMPING",
            paused_from_status: null,
            review_from_status: null,
            started_at: "2026-08-09T01:00:00Z",
            last_validated_at: "2026-08-09T01:00:00Z",
            retired_at: null,
            validated_playbook_lineage: {
              schema_version: "validated-growth-playbook.v1",
              content_hash: `sha256:${"2".repeat(64)}`,
              graduation_decision_ref: "graduation-decision:graduation-1",
              graduation_decision_version: 1,
              graduation_policy_input_hash: `sha256:${"f".repeat(64)}`,
              graduation_policy_output_hash: `sha256:${"1".repeat(64)}`,
              source_campaign_refs: [`autopilot-campaign:${campaignId}`],
            },
            revalidation_lineage: {
              schema_version: "growth-program-revalidation-rules.v1",
              content_hash: `sha256:${"3".repeat(64)}`,
              graduation_policy_version: "graduation-policy-v1",
              program_activation_policy_version: "program-activation-policy-v1",
            },
            created_at: "2026-08-09T01:00:00Z",
            updated_at: "2026-08-09T01:00:00Z",
          },
        ]),
      );
    }
    if (path.endsWith("/autopilot-campaigns")) {
      return jsonResponse(
        page([
          {
            id: campaignId,
            mandate_id: "mandate-1",
            mandate_version: 1,
            hypothesis_id: "hypothesis-1",
            experiment_id: experimentId,
            growth_program_id: null,
            product_snapshot_id: "product-snapshot-1",
            runtime_binding_id: "binding-1",
            activation_epoch: 1,
            binding_generation: 2,
            execution_mode: "DRY_RUN",
            simulation: true,
            scenario_id: scenarioId,
            version: 1,
            batch_ordinal: 1,
            execution_plan: {},
            target_count: 8,
            budget_cap: "100.00",
            status: "COMPLETED",
            statistics: {},
            started_at: "2026-08-06T01:00:00Z",
            completed_at: "2026-08-09T01:00:00Z",
            created_at: "2026-08-06T01:00:00Z",
            updated_at: "2026-08-06T03:00:00Z",
          },
          {
            id: programCampaignId,
            mandate_id: "mandate-1",
            mandate_version: 1,
            hypothesis_id: "hypothesis-1",
            experiment_id: null,
            growth_program_id: programId,
            product_snapshot_id: "product-snapshot-1",
            runtime_binding_id: "binding-1",
            activation_epoch: 1,
            binding_generation: 2,
            execution_mode: "DRY_RUN",
            simulation: true,
            scenario_id: scenarioId,
            version: 1,
            batch_ordinal: 1,
            execution_plan: { provider_profile: "OFFLINE_REPLAY", channel: "CORPORATE_EMAIL" },
            target_count: 10,
            budget_cap: "20.00",
            status: "RUNNING",
            statistics: {
              program_memory_ref: "memory-record:memory-1:v1",
              program_memory_content_hash: `sha256:${"e".repeat(64)}`,
              program_memory_version: 1,
              program_memory_authority: "CONTEXT_ONLY",
              provider_scenario_ref: "sintera-slice4-e2e-v1",
              account_batch_ref: "account-batch-sintera-009-016-v1",
            },
            started_at: "2026-08-09T01:00:00Z",
            completed_at: null,
            created_at: "2026-08-09T01:00:00Z",
            updated_at: "2026-08-09T01:00:00Z",
          },
        ]),
      );
    }
    if (path.endsWith("/prospect-journeys")) {
      return jsonResponse(
        page([
          journey(sentJourneyId, { account_profile: { company_name: "Alpha 工具" } }),
          journey(reviewJourneyId, {
            account_profile: { company_name: "Beta 待复核" },
            account_gate_status: "UNKNOWN",
            personalized_page_version_id: null,
            latest_policy_decision_id: null,
            latest_delivery_attempt_id: null,
            handoff_id: "handoff-review",
            status: "REVIEW",
          }),
          journey(engagedJourneyId, {
            account_profile: { company_name: "Gamma 电动工具" },
            latest_engagement_event_id: "event-inquiry",
            handoff_id: "handoff-inquiry",
            status: "HANDOFF",
          }),
        ]),
      );
    }
    if (path.endsWith("/handoffs")) {
      return jsonResponse(
        page([
          {
            id: "handoff-inquiry",
            execution_mode: "DRY_RUN",
            simulation: true,
            scenario_id: scenarioId,
            subject_type: "JOURNEY",
            subject_id: engagedJourneyId,
            journey_id: engagedJourneyId,
            handoff_type: "INQUIRY",
            reason_codes: ["INQUIRY_SUBMITTED"],
            source_event_id: "event-inquiry",
            priority: 90,
            status: "OPEN",
            assigned_to_id: null,
            resolution_code: null,
            opened_at: "2026-08-06T03:00:00Z",
            accepted_at: null,
            resolved_at: null,
            created_at: "2026-08-06T03:00:00Z",
            updated_at: "2026-08-06T03:00:00Z",
          },
          {
            id: "handoff-review",
            execution_mode: "DRY_RUN",
            simulation: true,
            scenario_id: scenarioId,
            subject_type: "JOURNEY",
            subject_id: reviewJourneyId,
            journey_id: reviewJourneyId,
            handoff_type: "ACCOUNT_REVIEW",
            reason_codes: ["CRITICAL_GATE_UNKNOWN"],
            source_event_id: null,
            priority: 60,
            status: "OPEN",
            assigned_to_id: null,
            resolution_code: null,
            opened_at: "2026-08-06T02:00:00Z",
            accepted_at: null,
            resolved_at: null,
            created_at: "2026-08-06T02:00:00Z",
            updated_at: "2026-08-06T02:00:00Z",
          },
        ]),
      );
    }
    if (path.endsWith("/search-rounds/latest-strategy")) {
      expect(url.searchParams.get("execution_mode")).toBe("DRY_RUN");
      return jsonResponse({ latest: null });
    }
    if (path.endsWith("/provider-health")) {
      return jsonResponse({
        providers: [
          {
            provider_id: "simulation-channel-v1",
            delivered: 1,
            sent: 0,
            failed: 0,
            submitted: 0,
            unknown: 0,
            event_count: 0,
            last_activity_at: "2026-08-06T02:00:00Z",
          },
        ],
        runtime: {
          binding_id: "binding-1",
          desired_state: "RUNNING",
          observed_state: "RUNNING",
          last_heartbeat_at: "2026-08-06T02:00:00Z",
          started_at: "2026-08-06T01:00:00Z",
          stopped_at: null,
          healthy: true,
        },
        recent_receipts: [
          {
            journey_id: "journey-1",
            provider_id: "simulation-channel-v1",
            status: "DELIVERED",
            provider_delivery_ref: "ref-delivery-1",
            provider_receipt_ref: "ref-receipt-1",
            attempted_at: "2026-08-06T02:00:00Z",
          },
        ],
      });
    }
    if (path.endsWith("/budget-status")) {
      return jsonResponse({
        mandate_id: "mandate-1",
        mandate_version: 1,
        total_budget: "100.00",
        currency: "CNY",
        budget_period: "月",
        reserved_total: "0.10",
        budget_state: "OK",
        reservation_count: 1,
        updated_at: "2026-08-06T02:00:00Z",
      });
    }
    throw new Error(`Unexpected request: ${path}${url.search}`);
  });
}

function liveOperationsApiFetch({
  includeJourney = true,
  pageVersions,
}: {
  includeJourney?: boolean;
  pageVersions?: PersonalizedPageVersion[];
} = {}) {
  const baseFetch = successfulApiFetch();
  const summary = journey(liveJourneyId, {
    campaign_id: "live-campaign-1",
    mandate_id: "live-mandate-1",
    runtime_binding_id: "live-binding-1",
    execution_mode: "LIVE",
    simulation: false,
    scenario_id: null,
    account_profile: { company_name: "恒立液压" },
    legal_entity_key: "legal-entity:CN-JS:91320000TEST",
    status: "PAGE_READY",
    delivery_readiness: "READY",
    personalized_page_version_id: livePageId,
    latest_delivery_attempt_id: null,
  });
  const pages = pageVersions ?? [
    {
      id: livePageId,
      campaign_id: "live-campaign-1",
      product_snapshot_id: "product-snapshot-1",
      version: 2,
      provider_binding_version: "catalog-page-v2",
      provider_page_version_ref: "opaque-page-ref-2",
      template_version: "growth-account-v2",
      approved_claim_refs: ["claim-1"],
      content_ref: "opaque-content-ref:must-not-be-rendered",
      content_hash: `sha256:${"c".repeat(64)}`,
      public_access: false,
      status: "READY",
      ready_at: "2026-08-10T04:00:00Z",
      disabled_at: null,
      expires_at: "2026-08-17T04:00:00Z",
      created_at: "2026-08-10T03:55:00Z",
      preview_allowed: true,
      preview_url: "https://preview.showra.example/controlled/page-v2",
    },
    {
      id: "legacy-page-1",
      campaign_id: "live-campaign-1",
      product_snapshot_id: "product-snapshot-1",
      version: 1,
      provider_binding_version: "catalog-page-v1",
      provider_page_version_ref: "opaque-page-ref-1",
      template_version: "growth-account-v1",
      approved_claim_refs: ["claim-1"],
      content_ref: "https://must-not-be-used.example/token-from-content-ref",
      content_hash: `sha256:${"d".repeat(64)}`,
      public_access: false,
      status: "READY",
      ready_at: "2026-08-09T04:00:00Z",
      disabled_at: null,
      expires_at: "2026-08-16T04:00:00Z",
      created_at: "2026-08-09T03:55:00Z",
    },
    {
      id: "validating-page-3",
      campaign_id: "live-campaign-1",
      product_snapshot_id: "product-snapshot-1",
      version: 3,
      provider_binding_version: "catalog-page-v3",
      provider_page_version_ref: "opaque-page-ref-3",
      template_version: "growth-account-v3",
      approved_claim_refs: ["claim-1"],
      content_ref: "opaque-content-ref:validating",
      content_hash: `sha256:${"e".repeat(64)}`,
      public_access: false,
      status: "VALIDATING",
      ready_at: null,
      disabled_at: null,
      expires_at: "2026-08-18T04:00:00Z",
      created_at: "2026-08-10T04:10:00Z",
      preview_allowed: true,
      preview_url: "https://preview.showra.example/must-not-open-before-ready",
    },
  ];

  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(input.toString(), "http://growth.test");
    const path = url.pathname;
    if (path.endsWith("/company-growth-teams/current/runtime")) {
      return jsonResponse({
        team: {
          id: "team-1",
          organization_id: "org-1",
          status: "ACTIVE",
          active_runtime_binding_id: "live-binding-1",
          agent_roster_version: "company-growth-roster-v2",
          last_event_cursor: 8,
          last_team_run_id: null,
          last_progress_at: "2026-08-10T04:00:00Z",
          next_wake_at: null,
          pause_reason: null,
          degraded_reason: null,
          version: 5,
          created_at: "2026-08-06T00:00:00Z",
          updated_at: "2026-08-10T04:00:00Z",
        },
        runtime_binding: {
          id: "live-binding-1",
          team_id: "team-1",
          execution_mode: "LIVE",
          execution_profile: "LIVE_SHADOW",
          simulation: false,
          scenario_id: null,
          scenario_version: null,
          activation_epoch: 6,
          mandate_id: "live-mandate-1",
          mandate_version: 2,
          generation: 1,
          desired_state: "RUNNING",
          observed_state: "RUNNING",
          last_domain_revision: 12,
          last_heartbeat_at: "2026-08-10T04:00:00Z",
          started_at: "2026-08-10T03:00:00Z",
          stopped_at: null,
          created_at: "2026-08-10T03:00:00Z",
          updated_at: "2026-08-10T04:00:00Z",
        },
      });
    }
    if (path.endsWith("/growth-mandates")) {
      return jsonResponse([liveResearchMandate({ status: "ACTIVE", version: 2 })]);
    }
    if (path.endsWith("/team-runs") || path.endsWith("/team-memory-records")) {
      return jsonResponse([]);
    }
    if (path.endsWith("/portfolio/dashboard")) {
      return jsonResponse({
        scope: { execution_mode: "LIVE", simulation: false, scenario_id: null },
        catalog_sync: {
          contract_version: "1.0",
          indexed_product_count: 1,
          last_event_cursor: 88,
          status: "IDLE",
          last_synced_at: "2026-08-10T03:00:00Z",
          last_error_code: "",
        },
        scenario: null,
        latest_portfolio_snapshot: null,
        product_classification: {
          product_count: 1,
          evaluated_product_count: 1,
          unevaluated_product_count: 0,
          detail_loaded_product_count: 1,
          by_category: [],
          by_readiness: [{ status: "READY", count: 1 }],
        },
        hypothesis_count: 1,
        opportunity_backlog_count: 0,
        selected_hypothesis: selectedHypothesis,
      });
    }
    if (path.endsWith("/opportunity-backlog")) return jsonResponse(page([]));
    if (path.endsWith(`/prospect-journeys/${liveJourneyId}`)) {
      return jsonResponse({
        ...summary,
        evidence_refs: [],
        evidence_objects: [],
        gate_results: [],
        score_components: [],
        channel_endpoints: [],
        page_versions: pages,
        message_versions: [],
        policy_decisions: [],
        delivery_attempts: [],
        engagement_events: [],
        followup_schedules: [],
        handoffs: [],
      });
    }
    if (path.endsWith(`/prospect-journeys/${liveJourneyId}/timeline`)) {
      return jsonResponse([]);
    }
    if (path.endsWith("/prospect-journeys")) {
      return jsonResponse(page(includeJourney ? [summary] : []));
    }
    if (
      ["/market-experiments", "/growth-programs", "/autopilot-campaigns", "/handoffs"].some(
        (suffix) => path.endsWith(suffix),
      )
    ) {
      return jsonResponse(page([]));
    }
    if (path.endsWith("/search-rounds/latest-strategy")) {
      return jsonResponse({ latest: null });
    }
    return baseFetch(input, init);
  });
}

beforeEach(() => {
  clearGrowthSession();
});

afterEach(() => {
  cleanup();
  clearGrowthSession();
  vi.unstubAllGlobals();
  window.location.hash = "";
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: originalViewportWidth,
  });
});

test("renders Slice 4 graduation, Program batch, and governed Memory without real-result claims", async () => {
  window.location.hash = "#results";
  const fetchMock = successfulApiFetch();
  vi.stubGlobal("fetch", fetchMock);

  render(<App />);

  expect(await screen.findByRole("heading", { name: "经营结果" })).toBeTruthy();

  // 经营结果页：发送链路与预算。
  expect(screen.getByRole("heading", { name: "发送链路与预算" })).toBeTruthy();
  expect(screen.getByText("运行健康")).toBeTruthy();
  expect(screen.getAllByText("simulation-channel-v1").length).toBeGreaterThan(0);
  expect(screen.getByText("1", { selector: "td" })).toBeTruthy();
  expect(screen.getByText("预算充足")).toBeTruthy();
  expect(screen.getByText("100 CNY")).toBeTruthy();
  expect(screen.getByText(/0.1 CNY/)).toBeTruthy();
  expect(screen.getByText(/每 30 秒自动刷新/)).toBeTruthy();

  // 运行记录页：产品准备度、实验、转正与团队。
  fireEvent.click(screen.getByRole("link", { name: "运行记录" }));
  await waitFor(() => expect(screen.getByRole("heading", { name: "运行记录" })).toBeTruthy());
  const classificationSection = screen
    .getByRole("heading", { name: "50 产品准备度" })
    .closest("section");
  expect(classificationSection).toBeTruthy();
  expect(within(classificationSection!).getByText("38")).toBeTruthy();
  expect(await screen.findByText("实验 11111111")).toBeTruthy();
  expect(screen.getByText("持续项目 66666666")).toBeTruthy();
  expect(screen.getByText("第 2 批")).toBeTruthy();
  expect(screen.getByText(/批次固定一致/)).toBeTruthy();
  expect(screen.getAllByText("GRADUATION_GATES_PASSED").length).toBeGreaterThan(0);
  expect(screen.getByText("2 个实际角色")).toBeTruthy();

  // 经营授权页。
  fireEvent.click(screen.getByRole("link", { name: "经营授权" }));
  await waitFor(() => expect(screen.getByRole("heading", { name: "经营授权" })).toBeTruthy());
  expect(screen.getByRole("heading", { name: "已确认的经营边界" })).toBeTruthy();
  expect(screen.getByText("允许 AI 在组合范围内自主扫描全部可推广产品")).toBeTruthy();
  expect(screen.getByText("CN-JS")).toBeTruthy();
  expect(screen.getByText(/company-growth-roster-v1/)).toBeTruthy();

  // 待我处理页。
  fireEvent.click(screen.getByRole("link", { name: /待我处理/ }));
  await waitFor(() => expect(screen.getByRole("heading", { name: "待我处理" })).toBeTruthy());
  expect(screen.getByText("Gamma 电动工具")).toBeTruthy();
  expect(screen.getByText("Beta 待复核")).toBeTruthy();
  expect(screen.getByText("客户询价")).toBeTruthy();
  expect(screen.getByText("企业主体复核")).toBeTruthy();
});

test("shows LIVE verified Journey pages as a controlled read-only view at mobile width", async () => {
  window.location.hash = "#results";
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    value: 375,
  });
  window.dispatchEvent(new Event("resize"));
  vi.stubGlobal("fetch", liveOperationsApiFetch());

  render(<App />);

  expect(await screen.findByRole("heading", { name: "获客进展" })).toBeTruthy();
  expect(
    within(screen.getByRole("navigation", { name: "Growth 主导航" })).getAllByRole("link"),
  ).toHaveLength(4);
  expect(screen.getByRole("heading", { name: "专属页面" })).toBeTruthy();

  const journeyCard = screen.getByRole("heading", { name: "恒立液压" }).closest("article");
  expect(journeyCard).toBeTruthy();
  expect(within(journeyCard!).getByText("页面就绪")).toBeTruthy();
  expect(within(journeyCard!).getByText("已关联服务端页面")).toBeTruthy();

  const trigger = within(journeyCard!).getByRole("button", {
    name: "查看客户与页面",
  });
  trigger.focus();
  expect(document.activeElement).toBe(trigger);
  fireEvent.click(trigger);

  const inspection = await screen.findByRole("region", { name: "恒立液压" });
  await waitFor(() => expect(document.activeElement).toBe(inspection));
  expect(within(inspection).getByRole("heading", { name: "受控页面版本" })).toBeTruthy();
  expect(within(inspection).getAllByText("受控预览 · 非公开")).toHaveLength(3);
  expect(within(inspection).getAllByText("当前版本")).toHaveLength(1);
  expect(within(inspection).getAllByText("v2").length).toBeGreaterThan(0);
  expect(within(inspection).getAllByText("growth-account-v2").length).toBeGreaterThan(0);
  expect(within(inspection).getAllByText("有效期")).toHaveLength(3);

  const preview = within(inspection).getByRole("link", {
    name: "在新窗口预览 恒立液压 专属页 v2",
  });
  expect(preview.getAttribute("href")).toBe("https://preview.showra.example/controlled/page-v2");
  expect(preview.getAttribute("target")).toBe("_blank");
  expect(preview.getAttribute("rel")?.split(" ")).toEqual(
    expect.arrayContaining(["noopener", "noreferrer"]),
  );
  expect(within(inspection).getAllByRole("link", { name: /在新窗口预览/ })).toHaveLength(1);
  expect(within(inspection).getByText(/服务端未授权预览/)).toBeTruthy();
  expect(within(inspection).getByText(/页面未处于 READY/)).toBeTruthy();
  expect(document.querySelector("iframe")).toBeNull();
  expect(document.querySelector('a[href*="must-not-be-used"]')).toBeNull();
  expect(screen.queryByText(/must-not-be-rendered|must-not-be-used/)).toBeNull();

  fireEvent.keyDown(inspection, { key: "Escape" });
  await waitFor(() => {
    expect(screen.queryByRole("region", { name: "恒立液压" })).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });
});

test("keeps UNVERIFIED LIVE discovery proposals out of Journey and page UI", async () => {
  window.location.hash = "#results";
  vi.stubGlobal("fetch", liveOperationsApiFetch({ includeJourney: false }));

  render(<App />);

  expect(await screen.findByRole("heading", { name: "获客进展" })).toBeTruthy();
  expect(screen.getByText("尚未有验证通过的客户")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /客户与页面/ })).toBeNull();
  expect(screen.queryByRole("link", { name: /新窗口预览/ })).toBeNull();
});

test("shows a typed Journey API error instead of fake zero-success metrics", async () => {
  window.location.hash = "#activity";
  const baseFetch = successfulApiFetch();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (
        [
          "/market-experiments",
          "/growth-programs",
          "/autopilot-campaigns",
          "/prospect-journeys",
          "/handoffs",
        ].some((suffix) => url.pathname.endsWith(suffix))
      ) {
        return jsonResponse({ code: "not_found" }, 404);
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "50 产品准备度" })).toBeTruthy();
  const alert = await screen.findByRole("alert");
  expect(within(alert).getByText("旅程数据暂不可用")).toBeTruthy();
  expect(within(alert).getByText(/资源不存在、已被组织隔离/)).toBeTruthy();
  expect(screen.queryByText(/尚未创建实验/)).toBeNull();
});

test("keeps authorization failure scoped to settings with a recovery action", async () => {
  window.location.hash = "#invest";
  const baseFetch = successfulApiFetch();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/company-growth-teams/current/runtime")) {
        return jsonResponse({ code: "permission_denied" }, 403);
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  const alert = await screen.findByRole("alert");
  expect(within(alert).getByText("授权边界暂不可用")).toBeTruthy();
  expect(within(alert).getByText(/当前账号或组织角色无权访问此资源/)).toBeTruthy();
  expect(within(alert).getByRole("button", { name: "重新读取" })).toBeTruthy();
});

test("logs in with JWT, binds the sole supplier organization, and renders its membership", async () => {
  const baseFetch = successfulApiFetch();
  const tokenRequests: Array<{ method: string; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      const headers = new Headers(init?.headers);

      if (url.pathname.endsWith("/auth/token")) {
        tokenRequests.push({
          method: init?.method ?? "GET",
          body: init?.body ? JSON.parse(String(init.body)) : null,
        });
        return jsonResponse({ access: "access-token", refresh: "refresh-token" });
      }
      if (url.pathname.endsWith("/organizations") && !headers.has("Authorization")) {
        return jsonResponse({ code: "not_authenticated" }, 401);
      }
      if (url.pathname.endsWith("/organizations")) {
        expect(headers.get("Authorization")).toBe("Bearer access-token");
      }
      if (url.pathname.endsWith("/context")) {
        expect(headers.get("Authorization")).toBe("Bearer access-token");
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "登录 Showra Growth" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("用户名"), {
    target: { value: "owner@sintera-pm.example" },
  });
  fireEvent.change(screen.getByLabelText("密码"), { target: { value: "correct-password" } });
  fireEvent.click(screen.getByRole("button", { name: "登录并读取组织" }));

  expect(await screen.findByRole("heading", { name: "经营结果" })).toBeTruthy();
  expect((screen.getByRole("combobox", { name: /当前组织/ }) as HTMLSelectElement).value).toBe(
    "org-1",
  );
  expect(screen.getByText(/owner@sintera-pm\.example · ORG_ADMIN/)).toBeTruthy();
  expect(tokenRequests).toEqual([
    {
      method: "POST",
      body: { username: "owner@sintera-pm.example", password: "correct-password" },
    },
  ]);
});

test("fills the test factory account into the login form without logging in", async () => {
  const baseFetch = successfulApiFetch();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/organizations") && !new Headers(init?.headers).has("Authorization")) {
        return jsonResponse({ code: "not_authenticated" }, 401);
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "登录 Showra Growth" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "填入测试账号" }));

  expect((screen.getByLabelText("用户名") as HTMLInputElement).value).toBe(
    "owner@sintera-pm.example",
  );
  expect((screen.getByLabelText("密码") as HTMLInputElement).value).toBe("showra-demo");
  expect(screen.getByText("已填入测试账号")).toBeTruthy();
  // Filling credentials must not trigger a login by itself.
  expect(screen.getByRole("button", { name: "登录并读取组织" })).toBeTruthy();
});

test("requires an explicit organization choice when a user belongs to multiple suppliers", async () => {
  const organizations = [
    {
      id: "org-1",
      name: "SINTERA 粉末冶金",
      slug: "sintera-slice2",
      type: "SUPPLIER",
      status: "ACTIVE",
      created_at: "2026-08-06T00:00:00Z",
      updated_at: "2026-08-06T00:00:00Z",
    },
    {
      id: "org-2",
      name: "华东精密件",
      slug: "east-precision",
      type: "SUPPLIER",
      status: "ACTIVE",
      created_at: "2026-08-06T00:00:00Z",
      updated_at: "2026-08-06T00:00:00Z",
    },
  ] as const;
  const baseFetch = successfulApiFetch();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/organizations")) return jsonResponse(organizations);
      if (url.pathname.endsWith("/context")) {
        const organizationId = new Headers(init?.headers).get("X-Organization-ID");
        const organization = organizations.find((item) => item.id === organizationId);
        if (!organization) return jsonResponse({ code: "not_found" }, 404);
        return jsonResponse({
          organization,
          membership: {
            id: `membership-${organization.id}`,
            organization_id: organization.id,
            user_id: 1,
            email: "owner@example.com",
            role: "ORG_ADMIN",
            is_active: true,
          },
        });
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "选择供应商组织" })).toBeTruthy();
  const organizationSelect = screen.getByLabelText("当前组织") as HTMLSelectElement;
  expect(organizationSelect.value).toBe("org-1");
  fireEvent.change(organizationSelect, { target: { value: "org-2" } });
  fireEvent.click(screen.getByRole("button", { name: "进入组织控制台" }));

  expect(await screen.findByRole("heading", { name: "经营结果" })).toBeTruthy();
  expect((screen.getByRole("combobox", { name: /当前组织/ }) as HTMLSelectElement).value).toBe(
    "org-2",
  );
  expect(screen.getByText(/owner@example\.com · ORG_ADMIN/)).toBeTruthy();
});

test("saves a Mandate draft, authorizes start once, and polls the persisted command", async () => {
  window.location.hash = "#invest";
  const baseFetch = successfulApiFetch();
  const writes: Array<{ path: string; method: string; headers: Headers; body: unknown }> = [];
  const command = {
    id: "command-1",
    command_type: "START",
    status: "PENDING",
    error_code: "",
    error_details: {},
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      const method = init?.method ?? "GET";
      const headers = new Headers(init?.headers);
      const body = init?.body ? JSON.parse(String(init.body)) : null;

      if (url.pathname.endsWith("/company-growth-teams/current/runtime")) {
        return jsonResponse({
          team: {
            id: "team-1",
            organization_id: "org-1",
            status: "READY",
            active_runtime_binding_id: null,
            agent_roster_version: "company-growth-roster-v1",
            last_event_cursor: 0,
            last_team_run_id: null,
            last_progress_at: null,
            next_wake_at: null,
            pause_reason: null,
            degraded_reason: null,
            version: 1,
            created_at: "2026-08-06T00:00:00Z",
            updated_at: "2026-08-06T00:00:00Z",
          },
          runtime_binding: null,
        });
      }
      if (url.pathname.endsWith("/growth-mandates") && method === "GET") {
        return jsonResponse([
          growthMandate({
            id: "live-mandate-1",
            execution_mode: "LIVE",
            status: "DRAFT",
            activated_at: null,
            allowed_channels: [],
            daily_delivery_limit: 0,
            total_budget: "0.00",
            created_at: "2026-08-07T00:00:00Z",
            updated_at: "2026-08-07T00:00:00Z",
          }),
          growthMandate({ status: "DRAFT", activated_at: null, version: 1 }),
        ]);
      }
      if (url.pathname.endsWith("/growth-mandates/mandate-1") && method === "PATCH") {
        writes.push({ path: url.pathname, method, headers, body });
        return jsonResponse(
          growthMandate({
            status: "DRAFT",
            activated_at: null,
            version: 2,
            daily_delivery_limit: 6,
            total_budget: "360.00",
          }),
        );
      }
      if (url.pathname.endsWith("/growth-mandates/mandate-1/authorize-and-start")) {
        writes.push({ path: url.pathname, method, headers, body });
        return jsonResponse(
          {
            mandate: growthMandate({ version: 2 }),
            command,
          },
          202,
        );
      }
      if (url.pathname.endsWith("/commands/command-1")) {
        return jsonResponse({ ...command, status: "APPLIED", applied_at: "2026-08-06T03:01:00Z" });
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "编辑授权 v1 草案" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("每日触达上限"), { target: { value: "6" } });
  fireEvent.change(screen.getByLabelText("总预算"), { target: { value: "360" } });
  fireEvent.click(screen.getByRole("button", { name: "授权并启动" }));

  expect(await screen.findByText("启动命令已应用，运行状态已由服务端确认。")).toBeTruthy();
  expect(screen.getByText(/Command command-1 · START · APPLIED/)).toBeTruthy();
  expect(writes).toHaveLength(2);
  expect(writes[0]).toMatchObject({
    method: "PATCH",
    body: {
      allowed_regions: ["CN-JS"],
      allowed_account_types: ["OEM整机厂"],
      daily_delivery_limit: 6,
      total_budget: "360.00",
      max_followups: 1,
    },
  });
  expect(writes[0].headers.get("If-Match")).toBe('"1"');
  expect(writes[1]).toMatchObject({
    method: "POST",
    body: { execution_profile: "OFFLINE_REPLAY", scenario_id: scenarioId },
  });
  expect(writes[1].headers.get("Idempotency-Key")).toMatch(/^growth-web:authorize-start:/);
  expect(writes.every((request) => request.headers.get("X-Organization-ID") === "org-1")).toBe(
    true,
  );
});

test("starts LIVE read-only research once through an independent lineage and keeps DRY_RUN untouched", async () => {
  window.location.hash = "#invest";
  const baseFetch = successfulApiFetch();
  const writes: Array<{ path: string; method: string; headers: Headers; body: unknown }> = [];
  let releaseAuthorization: () => void = () => undefined;
  const authorizationGate = new Promise<void>((resolve) => {
    releaseAuthorization = resolve;
  });
  const command = {
    id: "live-command-1",
    command_type: "START",
    status: "PENDING",
    error_code: "",
    error_details: {},
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      const method = init?.method ?? "GET";
      const headers = new Headers(init?.headers);
      const body = init?.body ? JSON.parse(String(init.body)) : null;

      if (url.pathname.endsWith("/company-growth-teams/current/runtime")) {
        return jsonResponse({
          team: {
            id: "team-1",
            organization_id: "org-1",
            status: "READY",
            active_runtime_binding_id: null,
            agent_roster_version: "company-growth-roster-v2",
            last_event_cursor: 0,
            last_team_run_id: null,
            last_progress_at: null,
            next_wake_at: null,
            pause_reason: null,
            degraded_reason: null,
            version: 1,
            created_at: "2026-08-06T00:00:00Z",
            updated_at: "2026-08-06T00:00:00Z",
          },
          runtime_binding: null,
        });
      }
      if (url.pathname.endsWith("/growth-mandates") && method === "GET") {
        return jsonResponse([growthMandate(), liveResearchMandate()]);
      }
      if (url.pathname.endsWith("/growth-mandates/live-mandate-1/authorize-live-research")) {
        writes.push({ path: url.pathname, method, headers, body });
        await authorizationGate;
        return jsonResponse(
          {
            mandate: liveResearchMandate({ status: "ACTIVE" }),
            runtime_binding: {
              id: "live-binding-1",
              execution_mode: "LIVE",
              execution_profile: "LIVE_SHADOW",
            },
            command,
            team_run_ref: "team-run:live-team-run-1",
            runtime_lane: "AGENT_LED_LIVE_RESEARCH_V2",
          },
          202,
        );
      }
      if (url.pathname.endsWith("/commands/live-command-1")) {
        return jsonResponse({ ...command, status: "APPLIED", applied_at: "2026-08-10T03:01:00Z" });
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "客户研究（只读）" })).toBeTruthy();
  expect(screen.getByText(/启动 AI 团队做公开企业信息研究/)).toBeTruthy();
  expect(screen.getByText("仅研究，不发送、不建渠道")).toBeTruthy();
  const button = screen.getByRole("button", { name: "授权并启动研究" });
  fireEvent.click(button);
  fireEvent.click(button);

  expect(await screen.findByText(/正在授权只读研究/)).toBeTruthy();
  expect((button as HTMLButtonElement).disabled).toBe(true);
  releaseAuthorization();
  const success = await screen.findByText(
    "只读研究已启动；客户侧发送仍为零，数据不会被升级为获客授权。",
  );
  await waitFor(() => expect(document.activeElement).toBe(success));
  expect((button as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/AGENT_LED_LIVE_RESEARCH_V2 · 运行任务/)).toBeTruthy();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({
    path: "/api/v1/growth/growth-mandates/live-mandate-1/authorize-live-research",
    method: "POST",
    body: {},
  });
  expect(writes[0].headers.get("Idempotency-Key")).toMatch(
    /^growth-web:authorize-live-research:live-mandate-1:/,
  );
  expect(writes[0].path).not.toContain("authorize-and-start");
});

test("creates a new LIVE research draft after the retired legacy mandate", async () => {
  window.location.hash = "#invest";
  const baseFetch = successfulApiFetch();
  const writes: Array<{ path: string; method: string; headers: Headers; body: unknown }> = [];
  let draftCreated = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      const method = init?.method ?? "GET";
      const headers = new Headers(init?.headers);
      const body = init?.body ? JSON.parse(String(init.body)) : null;

      if (url.pathname.endsWith("/company-growth-teams/current/runtime")) {
        return jsonResponse({
          team: {
            id: "team-1",
            organization_id: "org-1",
            status: "READY",
            active_runtime_binding_id: null,
            agent_roster_version: "company-growth-roster-v2",
            last_event_cursor: 0,
            last_team_run_id: null,
            last_progress_at: null,
            next_wake_at: null,
            pause_reason: null,
            degraded_reason: null,
            version: 2,
            created_at: "2026-08-06T00:00:00Z",
            updated_at: "2026-08-10T04:00:00Z",
          },
          runtime_binding: null,
        });
      }
      if (url.pathname.endsWith("/growth-mandates") && method === "GET") {
        return jsonResponse([
          growthMandate(),
          liveResearchMandate({
            id: draftCreated ? "live-mandate-2" : "live-mandate-1",
            status: draftCreated ? "DRAFT" : "REVOKED",
            version: draftCreated ? 2 : 1,
            activated_at: draftCreated ? null : "2026-08-07T00:00:00Z",
          }),
        ]);
      }
      if (url.pathname.endsWith("/growth-mandates/live-mandate-1/versions")) {
        writes.push({ path: url.pathname, method, headers, body });
        draftCreated = true;
        return jsonResponse(
          liveResearchMandate({ id: "live-mandate-2", status: "DRAFT", version: 2 }),
          201,
        );
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  const createButton = await screen.findByRole("button", {
    name: "创建新的研究草案",
  });
  fireEvent.click(createButton);

  expect(await screen.findByRole("button", { name: "授权并启动研究" })).toBeTruthy();
  expect(writes).toHaveLength(1);
  expect(writes[0]).toMatchObject({
    path: "/api/v1/growth/growth-mandates/live-mandate-1/versions",
    method: "POST",
    body: {},
  });
  expect(writes[0].headers.get("Idempotency-Key")).toMatch(
    /^growth-web:live-research-mandate-version:live-mandate-1:/,
  );
});

test("keeps LIVE research fail-closed and focuses the server error", async () => {
  window.location.hash = "#invest";
  const baseFetch = successfulApiFetch();
  let authorizationCalls = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      const method = init?.method ?? "GET";
      if (url.pathname.endsWith("/company-growth-teams/current/runtime")) {
        return jsonResponse({
          team: {
            id: "team-1",
            organization_id: "org-1",
            status: "READY",
            active_runtime_binding_id: null,
            agent_roster_version: "company-growth-roster-v2",
            last_event_cursor: 0,
            last_team_run_id: null,
            last_progress_at: null,
            next_wake_at: null,
            pause_reason: null,
            degraded_reason: null,
            version: 1,
            created_at: "2026-08-06T00:00:00Z",
            updated_at: "2026-08-06T00:00:00Z",
          },
          runtime_binding: null,
        });
      }
      if (url.pathname.endsWith("/growth-mandates") && method === "GET") {
        return jsonResponse([growthMandate(), liveResearchMandate()]);
      }
      if (url.pathname.endsWith("/growth-mandates/live-mandate-1/authorize-live-research")) {
        authorizationCalls += 1;
        return jsonResponse(
          {
            code: "live_research_runtime_binding_open",
            message: "团队已有未停止的运行时绑定，不能启动 LIVE research。",
          },
          409,
        );
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  const button = await screen.findByRole("button", { name: "授权并启动研究" });
  fireEvent.click(button);

  const alert = await screen.findByRole("alert");
  expect(alert.textContent).toContain("团队已有未停止的运行时绑定");
  await waitFor(() => expect(document.activeElement).toBe(alert));
  expect((button as HTMLButtonElement).disabled).toBe(false);
  expect(authorizationCalls).toBe(1);
});

test("opens a scoped Journey timeline and completes Handoff accept and resolve commands", async () => {
  window.location.hash = "#actions";
  const baseFetch = successfulApiFetch();
  let journeyStatus = "REVIEW";
  let handoffStatus = "OPEN";
  const writes: Array<{ path: string; method: string; headers: Headers; body: unknown }> = [];
  const reviewHandoff = {
    id: "handoff-review",
    execution_mode: "DRY_RUN",
    simulation: true,
    scenario_id: scenarioId,
    subject_type: "JOURNEY",
    subject_id: reviewJourneyId,
    journey_id: reviewJourneyId,
    handoff_type: "ACCOUNT_REVIEW",
    reason_codes: ["CRITICAL_GATE_UNKNOWN"],
    source_event_id: null,
    priority: 60,
    status: handoffStatus,
    assigned_to_id: null,
    resolution_code: null,
    opened_at: "2026-08-06T02:00:00Z",
    accepted_at: null,
    resolved_at: null,
    created_at: "2026-08-06T02:00:00Z",
    updated_at: "2026-08-06T02:00:00Z",
  };
  const journeySummary = () =>
    journey(reviewJourneyId, {
      account_profile: { company_name: "Beta 待复核" },
      account_gate_status: "UNKNOWN",
      status: journeyStatus,
      handoff_id: "handoff-review",
    });
  const currentHandoff = () => ({
    ...reviewHandoff,
    status: handoffStatus,
    assigned_to_id: handoffStatus === "OPEN" ? null : 1,
    resolution_code: handoffStatus === "RESOLVED" ? "EXCLUDE" : null,
  });

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      const method = init?.method ?? "GET";
      if (url.pathname.endsWith(`/prospect-journeys/${reviewJourneyId}`)) {
        return jsonResponse({
          ...journeySummary(),
          evidence_refs: [{ ref: "source:beta" }],
          evidence_objects: [{ id: "evidence-beta", status: "ACTIVE" }],
          gate_results: [{ id: "gate-beta", status: "UNKNOWN" }],
          score_components: [{ id: "score-beta", status: "ACTIVE" }],
          channel_endpoints: [],
          page_versions: [],
          message_versions: [],
          policy_decisions: [],
          delivery_attempts: [],
          engagement_events: [],
          followup_schedules: [],
          handoffs: [currentHandoff()],
        });
      }
      if (url.pathname.endsWith(`/prospect-journeys/${reviewJourneyId}/timeline`)) {
        return jsonResponse([
          {
            resource_type: "JOURNEY",
            resource_id: reviewJourneyId,
            occurred_at: "2026-08-06T01:00:00Z",
            resource: journeySummary(),
          },
          {
            resource_type: "EVIDENCE",
            resource_id: "evidence-beta",
            occurred_at: "2026-08-06T01:30:00Z",
            resource: { status: "ACTIVE" },
          },
          {
            resource_type: "HANDOFF",
            resource_id: "handoff-review",
            occurred_at: "2026-08-06T02:00:00Z",
            resource: currentHandoff(),
          },
        ]);
      }
      if (
        url.pathname.endsWith("/handoffs/handoff-review/accept") ||
        url.pathname.endsWith("/handoffs/handoff-review/resolve")
      ) {
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        writes.push({ path: url.pathname, method, headers: new Headers(init?.headers), body });
        if (url.pathname.endsWith("/accept")) {
          handoffStatus = "ACCEPTED";
        } else {
          handoffStatus = "RESOLVED";
          journeyStatus = "EXCLUDED";
        }
        return jsonResponse({
          handoff: currentHandoff(),
          journey: journeySummary(),
          replayed: false,
        });
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "接管队列" })).toBeTruthy();
  const betaCard = screen.getByRole("heading", { name: "Beta 待复核" }).closest("article");
  expect(betaCard).toBeTruthy();
  fireEvent.click(within(betaCard!).getByRole("button", { name: "查看旅程" }));

  expect(await screen.findByRole("heading", { name: "从发现到接管的服务端记录" })).toBeTruthy();
  expect(screen.getByText("外部证据")).toBeTruthy();
  expect(screen.getByText(/排序分仅用于资源排序，不表示采购或成交概率/)).toBeTruthy();

  fireEvent.click(within(betaCard!).getByRole("button", { name: "接受接管" }));
  const resolution = await screen.findByLabelText("解决方式");
  fireEvent.change(resolution, { target: { value: "EXCLUDE" } });
  fireEvent.click(screen.getByRole("button", { name: "确认解决" }));

  expect(await screen.findByText(/接管任务已按“确认不适配，排除企业”解决/)).toBeTruthy();
  expect(writes).toHaveLength(2);
  expect(writes[0]).toMatchObject({ method: "POST", body: {} });
  expect(writes[1]).toMatchObject({ method: "POST", body: { action: "EXCLUDE" } });
  expect(writes[0].headers.get("Idempotency-Key")).toMatch(
    /^growth-web:handoff:accept:handoff-review:/,
  );
  expect(writes[1].headers.get("Idempotency-Key")).toMatch(
    /^growth-web:handoff:resolve:EXCLUDE:handoff-review:/,
  );
  expect(writes.every((request) => request.headers.get("X-Organization-ID") === "org-1")).toBe(
    true,
  );
});

test("renders the dual-source chains with gate outcomes and evidence refs", async () => {
  window.location.hash = "#actions";
  const baseFetch = successfulApiFetch();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith(`/prospect-journeys/${reviewJourneyId}`)) {
        return jsonResponse({
          ...journey(reviewJourneyId, {
            account_profile: { company_name: "Beta 待复核" },
            account_gate_status: "PASS",
            status: "REVIEW",
            handoff_id: "handoff-review",
          }),
          evidence_refs: [{ ref: "source:identity" }, { ref: "source:chain" }],
          evidence_objects: [
            {
              id: "ev-identity",
              evidence_ref: "source:identity",
              scope: "ENTITY_IDENTITY",
              predicate: "LEGAL_ENTITY_EXISTS",
              provider_name: "enterprise-registry",
              fetched_at: "2026-08-06T01:30:00Z",
              confidence: 0.95,
              excerpt: "公开登记信息确认企业存续且运营中",
            },
            {
              id: "ev-chain",
              evidence_ref: "source:chain",
              scope: "DIRECT_CHAIN",
              predicate: "SUPPLIES_TO",
              provider_name: "industry-catalog",
              fetched_at: "2026-08-06T01:35:00Z",
              confidence: 0.8,
              excerpt: "出现在该行业的直接采购链条中",
            },
          ],
          gate_results: [
            {
              id: "gate-identity",
              gate_code: "ENTITY_IDENTITY",
              critical: true,
              outcome: "PASS",
              reason_codes: ["ENTITY_IDENTITY_VERIFIED"],
              evidence_refs: ["source:identity"],
            },
            {
              id: "gate-chain",
              gate_code: "DIRECT_PROCUREMENT_CHAIN",
              critical: true,
              outcome: "UNKNOWN",
              reason_codes: ["DIRECT_CHAIN_UNVERIFIED"],
              evidence_refs: ["source:chain"],
            },
          ],
          score_components: [],
          channel_endpoints: [],
          page_versions: [],
          message_versions: [],
          policy_decisions: [],
          delivery_attempts: [],
          engagement_events: [],
          followup_schedules: [],
          handoffs: [],
        });
      }
      if (url.pathname.endsWith(`/prospect-journeys/${reviewJourneyId}/timeline`)) {
        return jsonResponse([]);
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "接管队列" })).toBeTruthy();
  const betaCard = screen.getByRole("heading", { name: "Beta 待复核" }).closest("article");
  expect(betaCard).toBeTruthy();
  fireEvent.click(within(betaCard!).getByRole("button", { name: "查看旅程" }));

  expect(await screen.findByRole("heading", { name: "从发现到接管的服务端记录" })).toBeTruthy();
  expect(screen.getByRole("heading", { name: "企业主体身份" })).toBeTruthy();
  expect(screen.getByRole("heading", { name: "采购链条与需求信号" })).toBeTruthy();
  expect(screen.getAllByText("ENTITY_IDENTITY").length).toBeGreaterThan(0);
  expect(screen.getByText("ENTITY_IDENTITY_VERIFIED")).toBeTruthy();
  expect(screen.getAllByText("DIRECT_PROCUREMENT_CHAIN").length).toBeGreaterThan(0);
  expect(screen.getByText("DIRECT_CHAIN_UNVERIFIED")).toBeTruthy();
  expect(screen.getByText("公开登记信息确认企业存续且运营中")).toBeTruthy();
  expect(screen.getAllByText(/source:identity|source:chain/).length).toBeGreaterThan(0);
});

test("renders the LIVE strategy decision section and its empty state", async () => {
  window.location.hash = "#activity";
  const baseFetch = successfulApiFetch();
  const strategyResponses: Array<{ executionMode: string | null }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/search-rounds/latest-strategy")) {
        strategyResponses.push({ executionMode: url.searchParams.get("execution_mode") });
        return jsonResponse({
          latest: {
            search_run_id: "run-live-round-1",
            round_number: 2,
            run_status: "FAILED",
            action: "ITERATE",
            reason_codes: ["SOURCE_POLICY_CHANGED"],
            decision_input_hash: `sha256:${"9".repeat(64)}`,
            decision_hash: `sha256:${"8".repeat(64)}`,
            next_query_strategy_hash: `sha256:${"7".repeat(64)}`,
            next_scheduled_for: "2026-08-09T01:00:00Z",
            evaluated_at: "2026-08-08T02:15:00Z",
          },
        });
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);

  expect(await screen.findByRole("heading", { name: "运行记录" })).toBeTruthy();
  expect(await screen.findByRole("heading", { name: "研究策略决策" })).toBeTruthy();
  expect(screen.getByText("SOURCE_POLICY_CHANGED")).toBeTruthy();
  expect(screen.getByText("ROUND 2 · RUN FAILED")).toBeTruthy();
  expect(screen.getByText(/sha256:7{11}…7{7}/)).toBeTruthy();
  expect(screen.getByText(/2026年8月9日/)).toBeTruthy();
  expect(screen.queryByText(/当前研究轮次已完结或尚未开始/)).toBeNull();
  expect(strategyResponses).toContainEqual({ executionMode: "DRY_RUN" });
});

test("shows the strategy section empty state when no LIVE decision exists", async () => {
  window.location.hash = "#activity";
  const fetchMock = successfulApiFetch();
  vi.stubGlobal("fetch", fetchMock);

  render(<App />);

  expect(await screen.findByRole("heading", { name: "运行记录" })).toBeTruthy();
  expect(await screen.findByRole("heading", { name: "研究策略决策" })).toBeTruthy();
  expect(screen.getByText(/当前研究轮次已完结或尚未开始/)).toBeTruthy();
  expect(screen.queryByText("ROUND 1 · RUN")).toBeNull();
  expect(screen.queryByText("SOURCE_POLICY_CHANGED")).toBeNull();
});

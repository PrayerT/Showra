import { GrowthApiError, growthApiRequest, growthApiStream, patchGrowthDraft, postGrowthCommand } from "./apiClient";

export {
  GrowthApiError,
  clearGrowthSession,
  getGrowthOrganizationContext,
  getGrowthOrganizations,
  getGrowthSessionSnapshot,
  growthApiRequest,
  growthApiStream,
  loginGrowth,
  onGrowthAuthenticationExpired,
  patchGrowthDraft,
  postGrowthCommand,
  setGrowthOrganization,
  type GrowthAuthTokens,
  type GrowthHttpMethod,
  type GrowthMembership,
  type GrowthOrganization,
  type GrowthOrganizationContext,
  type GrowthRequestOptions,
} from "./apiClient";

export type ExecutionMode = "DRY_RUN" | "SANDBOX" | "LIVE";

export interface GrowthHealth {
  status: "ok";
  service: "showra-growth-api";
  phase: string;
}

export interface SimulationScenario {
  id: string;
  name: string;
  version: number;
  execution_mode: "DRY_RUN" | "SANDBOX";
  execution_profile: "OFFLINE_REPLAY" | "CONNECTED_AI" | "SANDBOX_CONTROLLED";
  seed: number;
  expected_product_count: number;
  manifest_item_count: number;
  simulation_override_count: number;
  clock_origin: string;
  duration_scale?: string | number;
  content_hash: string;
  status:
    | "DRAFT"
    | "VALIDATING"
    | "VALIDATED"
    | "ACTIVE"
    | "RETIRED"
    | "VALIDATION_FAILED"
    | "INVALIDATED";
}

export interface CountBucket {
  status?: string;
  category?: string;
  count: number;
}

export interface ProductMarketHypothesis {
  id: string;
  product_snapshot_id: string;
  application_scenario: string;
  downstream_industry: string;
  target_account_type: string;
  geographic_region: string;
  preferred_channel: string;
  value_proposition: string;
  conversion_action: string;
  supporting_evidence?: Array<Record<string, unknown>>;
  assumptions?: Array<Record<string, unknown> | string>;
  unknowns?: Array<Record<string, unknown> | string>;
  risks?: Array<Record<string, unknown> | string>;
  product_market_score: string;
  score_version: string;
  selection_rationale: Record<string, unknown>;
  confidence: string;
  status: string;
  content_hash: string;
}

export interface PortfolioDashboard {
  scope: {
    execution_mode: ExecutionMode;
    simulation: boolean;
    scenario_id: string | null;
  };
  catalog_sync: null | {
    contract_version: string;
    indexed_product_count: number;
    last_event_cursor: number;
    status: string;
    last_synced_at: string | null;
    last_error_code: string;
  };
  scenario: SimulationScenario | null;
  latest_portfolio_snapshot: null | {
    id: string;
    team_run_id: string;
    indexed_product_count: number;
    content_hash: string;
    created_at: string;
  };
  product_classification: {
    product_count: number;
    evaluated_product_count: number;
    unevaluated_product_count: number;
    detail_loaded_product_count: number;
    by_category: CountBucket[];
    by_readiness: CountBucket[];
  };
  hypothesis_count: number;
  opportunity_backlog_count: number;
  selected_hypothesis: ProductMarketHypothesis | null;
}

export interface OpportunityBacklogItem {
  id: string;
  hypothesis_id: string;
  hypothesis: ProductMarketHypothesis;
  priority: number;
  priority_reason_codes: string[];
  blocked_reason_codes: string[];
  next_review_at?: string | null;
  last_team_run_id: string | null;
}

export interface GrowthPortfolioView {
  dashboard: PortfolioDashboard;
  opportunities: OpportunityBacklogItem[];
}

export interface CompanyGrowthTeam {
  id: string;
  organization_id: string;
  status: string;
  active_runtime_binding_id: string | null;
  agent_roster_version: string;
  last_event_cursor: number;
  last_team_run_id: string | null;
  last_progress_at: string | null;
  next_wake_at: string | null;
  pause_reason: string | null;
  degraded_reason: string | null;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface TeamRuntimeBinding {
  id: string;
  team_id: string;
  execution_mode: ExecutionMode;
  execution_profile: string;
  simulation: boolean;
  scenario_id: string | null;
  scenario_version: number | null;
  activation_epoch: number;
  mandate_id: string;
  mandate_version: number;
  generation: number;
  desired_state: string;
  observed_state: string;
  last_domain_revision: number;
  last_heartbeat_at: string | null;
  started_at: string | null;
  stopped_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface TeamRuntimeView {
  team: CompanyGrowthTeam;
  runtime_binding: TeamRuntimeBinding | null;
}

export interface GrowthMandate {
  id: string;
  company_growth_team_id: string;
  execution_mode: ExecutionMode;
  portfolio_scope: Record<string, unknown>;
  allowed_product_ids: string[] | null;
  excluded_product_ids: string[];
  allowed_regions: string[];
  blocked_regions: string[];
  blocked_industries: string[];
  allowed_account_types: string[];
  allowed_channels: string[];
  daily_delivery_limit: number;
  total_budget: string;
  budget_period: string;
  max_followups: number;
  allowed_claim_policy: Record<string, unknown>;
  handoff_rules: Record<string, unknown>;
  allow_auto_create_experiment: boolean;
  allow_auto_promote: boolean;
  max_active_experiments: number;
  max_active_programs: number;
  experiment_budget_cap: string;
  program_budget_cap: string;
  effective_from: string;
  expires_at: string | null;
  status: string;
  version: number;
  supersedes_id: string | null;
  activated_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface TeamRun {
  id: string;
  runtime_binding_id: string;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  trigger_type: string;
  trigger_event_id: string | null;
  mandate_id: string;
  mandate_version: number;
  portfolio_snapshot_id: string | null;
  limits: Record<string, unknown>;
  status: string;
  outcome: string;
  usage: Record<string, unknown>;
  recovery_count: number;
  result_refs: string[];
  error_code: string | null;
  deadline_at: string;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RuntimeCommand {
  id: string;
  organization_id: string;
  team_id: string;
  runtime_binding_id: string | null;
  team_run_id: string | null;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  correlation_id: string;
  command_type: "START" | "PAUSE" | "RESUME" | "STOP" | "WAKE" | "CANCEL_TEAM_RUN";
  idempotency_key: string;
  request_hash: string;
  payload: Record<string, unknown>;
  target_generation: number | null;
  expected_state: string;
  status: "PENDING" | "OUTBOXED" | "DELIVERED" | "APPLIED" | "FAILED";
  domain_revision: number;
  actor_type: string;
  actor_id: string;
  delivered_at: string | null;
  applied_at: string | null;
  failed_at: string | null;
  error_code: string;
  error_details: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface MandateAuthorizeAndStartResponse {
  mandate: GrowthMandate;
  command: RuntimeCommand;
}

export interface LiveResearchAuthorizeResponse {
  mandate: GrowthMandate;
  runtime_binding: TeamRuntimeBinding;
  command: RuntimeCommand;
  team_run_ref: string;
  runtime_lane: "AGENT_LED_LIVE_RESEARCH_V2";
}

export interface GrowthMandateDraftPatch {
  allowed_regions?: string[];
  allowed_account_types?: string[];
  daily_delivery_limit?: number;
  total_budget?: string;
  max_followups?: number;
  experiment_budget_cap?: string;
  program_budget_cap?: string;
}

export interface TeamWorkItem {
  id: string;
  team_run_id: string;
  assigned_role: string;
  work_type: string;
  subject_type: string;
  subject_id: string;
  status: string;
  attempt_count: number;
  output_artifact_ids: string[];
  agent_definition_version: string;
  prompt_version: string;
  model_snapshot: string;
  toolset_version: string;
  error_code: string | null;
  created_at: string;
  updated_at: string;
}

export interface AgentArtifact {
  id: string;
  team_run_id: string;
  work_item_id: string;
  producer_role: string;
  artifact_type: string;
  schema_version: string;
  epistemic_classification: string;
  status: string;
  reason_codes: string[];
  content_hash: string;
  created_at: string;
}

export interface MemoryRecord {
  id: string;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  scope_type: string;
  scope_id: string;
  memory_type: string;
  content_hash: string | null;
  epistemic_classification: string;
  source_refs: Array<Record<string, unknown>>;
  source_artifact_id: string | null;
  status: string;
  confidence: string;
  valid_from: string;
  expires_at: string | null;
  supersedes_id: string | null;
  created_by_role: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface GrowthControlPlaneView {
  runtime: TeamRuntimeView;
  mandates: GrowthMandate[];
  teamRuns: TeamRun[];
  latestTeamRun: TeamRun | null;
  workItems: TeamWorkItem[];
  artifacts: AgentArtifact[];
  memories: MemoryRecord[];
}

export interface MarketExperiment {
  id: string;
  mandate_id: string;
  mandate_version: number;
  hypothesis_id: string;
  product_snapshot_id: string;
  runtime_binding_id: string;
  activation_epoch: number;
  binding_generation: number;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  version: number;
  experiment_budget: string;
  target_sample_size: number;
  daily_delivery_limit: number;
  success_criteria: Record<string, unknown>;
  stop_conditions: Record<string, unknown>;
  status: string;
  statistics: Record<string, unknown>;
  started_at: string | null;
  evaluation_due_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export type GraduationDecisionKind = "PROMOTE" | "ITERATE" | "STOP" | "INCONCLUSIVE" | "REVIEW";

export interface GraduationDecision {
  id: string;
  experiment_id: string;
  mandate_id: string;
  mandate_version: number;
  hypothesis_id: string;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  correlation_id: string;
  decision: GraduationDecisionKind;
  reason_codes: string[];
  evidence_summary: Record<string, unknown>;
  risk_metrics: Record<string, unknown>;
  unit_economics: Record<string, unknown>;
  recommendation_artifact_id: string | null;
  decided_by: "RULE" | "HUMAN";
  policy_version: string;
  policy_input_hash: string;
  policy_output_hash: string;
  decision_version: number;
  supersedes_id: string | null;
  decision_at: string;
  evidence_ref_count: number;
  result_ref_count: number;
  created_at: string;
}

export interface GrowthProgram {
  id: string;
  organization_id: string;
  team_id: string;
  mandate_id: string;
  mandate_version: number;
  source_experiment_id: string;
  hypothesis_id: string;
  product_snapshot_id: string;
  runtime_binding_id: string;
  activation_epoch: number;
  binding_generation: number;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  correlation_id: string;
  version: number;
  program_budget_cap: string;
  daily_delivery_limit: number;
  max_active_campaigns: number;
  status: string;
  paused_from_status: string | null;
  review_from_status: string | null;
  started_at: string;
  last_validated_at: string;
  retired_at: string | null;
  validated_playbook_lineage: {
    schema_version: string | null;
    content_hash: string | null;
    graduation_decision_ref: string | null;
    graduation_decision_version: number | null;
    graduation_policy_input_hash: string | null;
    graduation_policy_output_hash: string | null;
    source_campaign_refs: string[];
  };
  revalidation_lineage: {
    schema_version: string | null;
    content_hash: string | null;
    graduation_policy_version: string | null;
    program_activation_policy_version: string | null;
  };
  created_at: string;
  updated_at: string;
}

export interface AutopilotCampaign {
  id: string;
  mandate_id: string;
  mandate_version: number;
  hypothesis_id: string;
  experiment_id: string | null;
  growth_program_id: string | null;
  product_snapshot_id: string;
  runtime_binding_id: string;
  activation_epoch: number;
  binding_generation: number;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  version: number;
  batch_ordinal: number;
  execution_plan: Record<string, unknown>;
  target_count: number;
  budget_cap: string;
  status: string;
  statistics: Record<string, unknown>;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProspectJourney {
  id: string;
  campaign_id: string;
  mandate_id: string;
  mandate_version: number;
  hypothesis_id: string;
  product_snapshot_id: string;
  runtime_binding_id: string;
  activation_epoch: number;
  binding_generation: number;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  normalized_account_key: string;
  legal_entity_key: string;
  account_profile: Record<string, unknown>;
  account_type: string;
  account_gate_status: string;
  account_match_score: string;
  priority_band: string;
  risks: Array<Record<string, unknown> | string>;
  unknowns: Array<Record<string, unknown> | string>;
  delivery_readiness: string;
  personalized_page_version_id: string | null;
  latest_policy_decision_id: string | null;
  latest_delivery_attempt_id: string | null;
  latest_engagement_event_id: string | null;
  followup_schedule_id: string | null;
  handoff_id: string | null;
  outcome: string;
  status: string;
  version: number;
  created_at: string;
  updated_at: string;
}

export type PersonalizedPageVersionStatus =
  "GENERATED" | "VALIDATING" | "READY" | "BLOCKED" | "DISABLED" | "EXPIRED" | "FAILED";

export interface PersonalizedPageVersion {
  id: string;
  campaign_id: string;
  product_snapshot_id: string;
  version: number;
  provider_binding_version: string;
  provider_page_version_ref: string;
  template_version: string;
  approved_claim_refs: string[];
  content_ref: string;
  content_hash: string;
  public_access: boolean;
  status: PersonalizedPageVersionStatus;
  ready_at: string | null;
  disabled_at: string | null;
  expires_at: string;
  created_at: string;
  /**
   * Preview capability is decided by the Growth API. Older deployments omit
   * both fields; clients must then keep the page read-only with no link.
   */
  preview_allowed?: boolean;
  preview_url?: string | null;
}

export interface ProspectJourneyDetail extends ProspectJourney {
  evidence_refs: Array<Record<string, unknown> | string>;
  evidence_objects: Array<Record<string, unknown>>;
  gate_results: Array<Record<string, unknown>>;
  score_components: Array<Record<string, unknown>>;
  channel_endpoints: Array<Record<string, unknown>>;
  page_versions: PersonalizedPageVersion[];
  message_versions: Array<Record<string, unknown>>;
  policy_decisions: Array<Record<string, unknown>>;
  delivery_attempts: Array<Record<string, unknown>>;
  engagement_events: Array<Record<string, unknown>>;
  followup_schedules: Array<Record<string, unknown>>;
  handoffs: Handoff[];
}

export interface ProspectJourneyTimelineEntry {
  resource_type: string;
  resource_id: string;
  occurred_at: string;
  resource: Record<string, unknown>;
}

export interface Handoff {
  id: string;
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
  subject_type: string;
  subject_id: string;
  journey_id: string | null;
  handoff_type: string;
  reason_codes: string[];
  source_event_id: string | null;
  priority: number;
  status: string;
  assigned_to_id: number | string | null;
  resolution_code: string | null;
  opened_at: string;
  accepted_at: string | null;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
}

export type HandoffResolutionAction =
  "RESUME_SCREENING" | "EXCLUDE" | "CONVERT" | "CLOSE_NOT_CONVERTED";

export interface HandoffCommandResponse {
  handoff: Handoff;
  journey: ProspectJourney | null;
  replayed: boolean;
}

export interface SearchRoundStrategyDecision {
  search_run_id: string;
  round_number: number;
  run_status: string;
  action: string;
  reason_codes: string[];
  decision_input_hash: string;
  decision_hash: string;
  next_query_strategy_hash: string | null;
  next_scheduled_for: string | null;
  evaluated_at: string;
}

export interface LatestSearchRoundStrategyView {
  latest: SearchRoundStrategyDecision | null;
}

export interface JourneyOperationsView {
  experiments: MarketExperiment[];
  graduationDecisions: GraduationDecision[];
  programs: GrowthProgram[];
  campaigns: AutopilotCampaign[];
  journeys: ProspectJourney[];
  handoffs: Handoff[];
  latestStrategy: SearchRoundStrategyDecision | null;
}

export interface ProviderHealthSlot {
  provider_id: string;
  delivered: number;
  sent: number;
  failed: number;
  submitted: number;
  unknown: number;
  event_count: number;
  last_activity_at: string | null;
}

export interface ProviderRuntimeHealth {
  binding_id: string | null;
  desired_state: string | null;
  observed_state: string | null;
  last_heartbeat_at: string | null;
  started_at: string | null;
  stopped_at: string | null;
  healthy: boolean;
}

export interface ProviderReceiptRef {
  journey_id: string;
  provider_id: string;
  status: string;
  provider_delivery_ref: string;
  provider_receipt_ref: string;
  attempted_at: string | null;
}

export interface ProviderHealthView {
  providers: ProviderHealthSlot[];
  runtime: ProviderRuntimeHealth;
  recent_receipts: ProviderReceiptRef[];
}

export type BudgetState = "OK" | "EXHAUSTED" | "NO_MANDATE";

export interface BudgetStatusView {
  mandate_id: string | null;
  mandate_version: number | null;
  total_budget: string | null;
  currency: string | null;
  budget_period: string | null;
  reserved_total: string | null;
  budget_state: BudgetState;
  reservation_count: number;
  updated_at: string | null;
}

export interface LiveResearchCounts {
  total: number;
  running: number;
  completed?: number;
  failed?: number;
  succeeded?: number;
  failed_retryable?: number;
  failed_terminal?: number;
  ambiguous?: number;
}

export interface LiveResearchSummary {
  search_runs: LiveResearchCounts;
  search_attempts: LiveResearchCounts;
  candidate_observations: number;
  source_evidence_snapshots: number;
  legal_entity_identities: number;
  live_shadow_studies: number;
}

export interface CursorPage<T> {
  count: number;
  limit: number;
  returned_count: number;
  next_cursor: string | null;
  results: T[];
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  return growthApiRequest<T>(path, { signal });
}

async function getOptionalJson<T>(path: string, signal?: AbortSignal): Promise<T | null> {
  try {
    return await growthApiRequest<T>(path, { signal });
  } catch (error) {
    if (error instanceof GrowthApiError && error.status === 404) return null;
    throw error;
  }
}

function pathWithCursor(path: string, cursor: string): string {
  const [pathname, rawQuery = ""] = path.split("?", 2);
  const query = new URLSearchParams(rawQuery);
  query.set("cursor", cursor);
  return `${pathname}?${query.toString()}`;
}

async function getAllCursorPages<T>(path: string, signal?: AbortSignal): Promise<T[]> {
  const results: T[] = [];
  const seenCursors = new Set<string>();
  let requestPath = path;
  for (let pageNumber = 0; pageNumber < 1_000; pageNumber += 1) {
    const page = await getJson<CursorPage<T> | T[]>(requestPath, signal);
    // Keep rolling deployment compatibility with the pre-pagination read API.
    if (Array.isArray(page)) return [...results, ...page];
    if (!Array.isArray(page.results) || page.returned_count !== page.results.length) {
      throw new Error("Growth API 分页响应的页内计数不一致。");
    }
    results.push(...page.results);
    if (!page.next_cursor) {
      return results;
    }
    if (seenCursors.has(page.next_cursor)) {
      throw new Error("Growth API 返回了重复分页游标。");
    }
    seenCursors.add(page.next_cursor);
    requestPath = pathWithCursor(path, page.next_cursor);
  }
  throw new Error("Growth API 分页数量超过安全上限。");
}

function modeScopeQuery(scope: PortfolioDashboard["scope"]): string {
  if (scope.execution_mode !== "LIVE" && !scope.scenario_id) {
    throw new Error("缺少运行上下文，暂时无法读取旅程数据。");
  }
  const query = new URLSearchParams({ execution_mode: scope.execution_mode });
  if (scope.scenario_id) query.set("scenario_id", scope.scenario_id);
  return query.toString();
}

interface ModeScopedResource {
  execution_mode: ExecutionMode;
  simulation: boolean;
  scenario_id: string | null;
}

function assertExactScope<T extends ModeScopedResource>(
  resource: string,
  scope: PortfolioDashboard["scope"],
  items: T[],
): T[] {
  const mismatched = items.find(
    (item) =>
      item.execution_mode !== scope.execution_mode ||
      item.simulation !== scope.simulation ||
      item.scenario_id !== scope.scenario_id,
  );
  if (mismatched) {
    throw new Error(`${resource} 返回的数据不属于当前运行上下文，已停止展示。`);
  }
  return items;
}

function newestFirst<T extends { created_at: string }>(items: T[]): T[] {
  return [...items].sort((left, right) => right.created_at.localeCompare(left.created_at));
}

export async function getGrowthHealth(signal?: AbortSignal): Promise<GrowthHealth> {
  return growthApiRequest<GrowthHealth>("/health/live", {
    signal,
    authentication: "omit",
    organization: "omit",
    retryUnauthorized: false,
  });
}

export async function getGrowthPortfolioView(
  signal?: AbortSignal,
  preferredScope?: PortfolioDashboard["scope"],
): Promise<GrowthPortfolioView> {
  let scope = preferredScope;
  if (!scope) {
    const scenarios = await getAllCursorPages<SimulationScenario>(
      "/simulation-scenarios?execution_mode=DRY_RUN",
      signal,
    );
    const scenario =
      scenarios.find((item) => item.status === "ACTIVE") ??
      scenarios.find((item) => item.status === "VALIDATED") ??
      scenarios[0];
    if (!scenario) {
      throw new Error("当前组织没有可读取的运行上下文。");
    }
    scope = {
      execution_mode: scenario.execution_mode,
      simulation: true,
      scenario_id: scenario.id,
    };
  }
  const query = modeScopeQuery(scope);
  const [dashboard, opportunities] = await Promise.all([
    getJson<PortfolioDashboard>(`/portfolio/dashboard?${query}`, signal),
    getAllCursorPages<OpportunityBacklogItem>(`/opportunity-backlog?${query}`, signal),
  ]);
  return { dashboard, opportunities };
}

export async function getGrowthControlPlaneView(
  signal?: AbortSignal,
): Promise<GrowthControlPlaneView> {
  const [runtime, mandates, rawTeamRuns] = await Promise.all([
    getJson<TeamRuntimeView>("/company-growth-teams/current/runtime", signal),
    getJson<GrowthMandate[]>("/growth-mandates", signal),
    getJson<TeamRun[]>("/team-runs", signal),
  ]);
  const teamRuns = newestFirst(rawTeamRuns);
  const activeBindingId = runtime.runtime_binding?.id ?? null;
  const latestTeamRun = activeBindingId
    ? (teamRuns.find((teamRun) => teamRun.runtime_binding_id === activeBindingId) ?? null)
    : null;
  const workItems = latestTeamRun
    ? await getJson<TeamWorkItem[]>(`/team-runs/${latestTeamRun.id}/work-items`, signal)
    : [];
  const binding = runtime.runtime_binding;
  let memories: MemoryRecord[] = [];
  if (binding?.execution_profile === "RUNTIME_PROBE") {
    memories = await getJson<MemoryRecord[]>(
      "/team-memory-records?execution_mode=DRY_RUN&runtime_probe=true",
      signal,
    );
  } else if (
    binding &&
    (binding.execution_mode === "LIVE" || (binding.simulation && binding.scenario_id))
  ) {
    const scope = {
      execution_mode: binding.execution_mode,
      simulation: binding.simulation,
      scenario_id: binding.scenario_id,
    };
    memories = assertExactScope(
      "MemoryRecord",
      scope,
      await getJson<MemoryRecord[]>(`/team-memory-records?${modeScopeQuery(scope)}`, signal),
    );
  }
  const artifactPages = await Promise.all(
    workItems
      .slice(0, 16)
      .map((item) => getJson<AgentArtifact[]>(`/team-work-items/${item.id}/artifacts`, signal)),
  );
  return {
    runtime,
    mandates: newestFirst(mandates),
    teamRuns,
    latestTeamRun,
    workItems,
    artifacts: artifactPages.flat(),
    memories: newestFirst(memories),
  };
}

export interface TeamRunTimelineEntry {
  resource_type: "TEAM_RUN" | "WORK_ITEM" | "ARTIFACT" | "EVENT" | "MEMORY" | "COMMAND";
  occurred_at: string;
  resource: Record<string, unknown>;
}

export async function getTeamRunTimeline(
  runId: string,
  signal?: AbortSignal,
): Promise<TeamRunTimelineEntry[]> {
  return getJson<TeamRunTimelineEntry[]>(
    "/team-runs/" + runId + "/timeline",
    signal,
  );
}

export async function streamTeamRunTimeline(
  runId: string,
  onBatch: (entries: TeamRunTimelineEntry[]) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await growthApiStream(
    "/team-runs/" + runId + "/timeline?stream=1",
    signal,
  );
  if (!response.body) {
    throw new GrowthApiError("当前浏览器不支持流式读取。", {
      status: 0,
      code: "stream_unsupported",
    });
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary >= 0) {
      const chunk = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      const lines = chunk.split("\n");
      let event = "message";
      let data = "";
      for (const line of lines) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (!data) {
        boundary = buffer.indexOf("\n\n");
        continue;
      }
      try {
        const payload = JSON.parse(data) as {
          message?: string;
          entries?: TeamRunTimelineEntry[];
        };
        if (event === "error") {
          throw new GrowthApiError(payload.message ?? "运行流已结束。", {
            status: 0,
            code: "timeline_stream_error",
          });
        }
        if (event === "timeline" && Array.isArray(payload.entries)) {
          onBatch(payload.entries);
        }
      } catch (error) {
        if (error instanceof GrowthApiError) throw error;
        // 忽略单条无法解析的心跳或空数据，保持连接继续。
      }
      boundary = buffer.indexOf("\n\n");
    }
  }
}

export async function createGrowthMandateVersion(
  mandateId: string,
  overrides: GrowthMandateDraftPatch,
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<GrowthMandate> {
  return postGrowthCommand<GrowthMandate>(`/growth-mandates/${mandateId}/versions`, {
    body: overrides,
    idempotencyKey,
    signal,
  });
}

export async function updateGrowthMandateDraft(
  mandateId: string,
  version: number,
  values: GrowthMandateDraftPatch,
  signal?: AbortSignal,
): Promise<GrowthMandate> {
  return patchGrowthDraft<GrowthMandate>(`/growth-mandates/${mandateId}`, {
    body: values,
    version,
    signal,
  });
}

export async function authorizeAndStartGrowthMandate(
  mandateId: string,
  startContext: { execution_profile: "RUNTIME_PROBE" | "OFFLINE_REPLAY"; scenario_id?: string },
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<MandateAuthorizeAndStartResponse> {
  return postGrowthCommand<MandateAuthorizeAndStartResponse>(
    `/growth-mandates/${mandateId}/authorize-and-start`,
    {
      body: startContext,
      idempotencyKey,
      signal,
    },
  );
}

export async function authorizeLiveResearchMandate(
  mandateId: string,
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<LiveResearchAuthorizeResponse> {
  return postGrowthCommand<LiveResearchAuthorizeResponse>(
    `/growth-mandates/${mandateId}/authorize-live-research`,
    {
      idempotencyKey,
      signal,
    },
  );
}

export async function getGrowthRuntimeCommand(
  commandId: string,
  signal?: AbortSignal,
): Promise<RuntimeCommand> {
  return getJson<RuntimeCommand>(`/commands/${commandId}`, signal);
}

function waitForNextPoll(delayMs: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("The operation was aborted.", "AbortError"));
      return;
    }
    const handleAbort = () => {
      window.clearTimeout(timeout);
      reject(new DOMException("The operation was aborted.", "AbortError"));
    };
    const timeout = window.setTimeout(() => {
      signal?.removeEventListener("abort", handleAbort);
      resolve();
    }, delayMs);
    signal?.addEventListener("abort", handleAbort, { once: true });
  });
}

export async function pollGrowthRuntimeCommand(
  commandId: string,
  {
    signal,
    intervalMs = 1_000,
    timeoutMs = 20_000,
    onUpdate,
  }: {
    signal?: AbortSignal;
    intervalMs?: number;
    timeoutMs?: number;
    onUpdate?: (command: RuntimeCommand) => void;
  } = {},
): Promise<RuntimeCommand> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() <= deadline) {
    const command = await getGrowthRuntimeCommand(commandId, signal);
    onUpdate?.(command);
    if (command.status === "APPLIED") return command;
    if (command.status === "FAILED") {
      throw new GrowthApiError("启动命令执行失败；系统未把期望状态显示为已运行。", {
        status: 409,
        code: command.error_code || "runtime_command_failed",
        details: command.error_details,
      });
    }
    await waitForNextPoll(intervalMs, signal);
  }
  throw new GrowthApiError("启动命令仍在处理中。可刷新页面继续查看，系统不会重复提交命令。", {
    status: 408,
    code: "runtime_command_poll_timeout",
  });
}

export async function getJourneyOperationsView(
  scope: PortfolioDashboard["scope"],
  signal?: AbortSignal,
): Promise<JourneyOperationsView> {
  const query = modeScopeQuery(scope);
  const [experiments, programs, campaigns, journeys, handoffs, latestStrategy] = await Promise.all([
    getAllCursorPages<MarketExperiment>(`/market-experiments?${query}`, signal),
    getAllCursorPages<GrowthProgram>(`/growth-programs?${query}`, signal),
    getAllCursorPages<AutopilotCampaign>(`/autopilot-campaigns?${query}`, signal),
    getAllCursorPages<ProspectJourney>(`/prospect-journeys?${query}`, signal),
    getAllCursorPages<Handoff>(`/handoffs?${query}`, signal),
    getJson<LatestSearchRoundStrategyView>(`/search-rounds/latest-strategy?${query}`, signal),
  ]);
  const scopedExperiments = assertExactScope("MarketExperiment", scope, experiments);
  const graduationDecisions = (
    await Promise.all(
      scopedExperiments.map((experiment) =>
        getOptionalJson<GraduationDecision>(
          `/market-experiments/${experiment.id}/graduation-decision?${query}`,
          signal,
        ),
      ),
    )
  ).filter((item): item is GraduationDecision => item !== null);
  return {
    experiments: newestFirst(scopedExperiments),
    graduationDecisions: newestFirst(
      assertExactScope("GraduationDecision", scope, graduationDecisions),
    ),
    programs: newestFirst(assertExactScope("GrowthProgram", scope, programs)),
    campaigns: newestFirst(assertExactScope("AutopilotCampaign", scope, campaigns)),
    journeys: newestFirst(assertExactScope("ProspectJourney", scope, journeys)),
    handoffs: newestFirst(assertExactScope("Handoff", scope, handoffs)),
    latestStrategy: latestStrategy.latest,
  };
}

export async function getProviderHealthView(
  scope: PortfolioDashboard["scope"],
  signal?: AbortSignal,
): Promise<ProviderHealthView> {
  return getJson<ProviderHealthView>(`/provider-health?${modeScopeQuery(scope)}`, signal);
}

export async function getBudgetStatusView(
  scope: PortfolioDashboard["scope"],
  signal?: AbortSignal,
): Promise<BudgetStatusView> {
  return getJson<BudgetStatusView>(`/budget-status?${modeScopeQuery(scope)}`, signal);
}

export async function getLiveResearchSummary(
  signal?: AbortSignal,
): Promise<LiveResearchSummary> {
  return getJson<LiveResearchSummary>("/live-research-summary", signal);
}

export async function getProspectJourneyDetail(
  journeyId: string,
  scope: PortfolioDashboard["scope"],
  signal?: AbortSignal,
): Promise<ProspectJourneyDetail> {
  const detail = await getJson<ProspectJourneyDetail>(
    `/prospect-journeys/${journeyId}?${modeScopeQuery(scope)}`,
    signal,
  );
  return assertExactScope("ProspectJourney", scope, [detail])[0];
}

export async function getProspectJourneyTimeline(
  journeyId: string,
  scope: PortfolioDashboard["scope"],
  signal?: AbortSignal,
): Promise<ProspectJourneyTimelineEntry[]> {
  const entries = await getJson<ProspectJourneyTimelineEntry[]>(
    `/prospect-journeys/${journeyId}/timeline?${modeScopeQuery(scope)}`,
    signal,
  );
  const invalid = entries.find(
    (entry) =>
      !entry.resource_type ||
      !entry.resource_id ||
      !entry.occurred_at ||
      !entry.resource ||
      typeof entry.resource !== "object",
  );
  if (invalid) throw new Error("Journey 时间线返回了不完整的持久资源。");
  const ordered = [...entries].sort((left, right) => {
    const timeOrder = left.occurred_at.localeCompare(right.occurred_at);
    if (timeOrder !== 0) return timeOrder;
    const typeOrder = left.resource_type.localeCompare(right.resource_type);
    return typeOrder !== 0 ? typeOrder : left.resource_id.localeCompare(right.resource_id);
  });
  if (ordered.some((entry, index) => entry !== entries[index])) {
    throw new Error("Journey 时间线顺序不稳定，已停止展示。");
  }
  return entries;
}

export async function getProspectJourneyInspection(
  journeyId: string,
  scope: PortfolioDashboard["scope"],
  signal?: AbortSignal,
): Promise<{ detail: ProspectJourneyDetail; timeline: ProspectJourneyTimelineEntry[] }> {
  const [detail, timeline] = await Promise.all([
    getProspectJourneyDetail(journeyId, scope, signal),
    getProspectJourneyTimeline(journeyId, scope, signal),
  ]);
  return { detail, timeline };
}

function validateHandoffCommandResponse(
  response: HandoffCommandResponse,
  scope: PortfolioDashboard["scope"],
): HandoffCommandResponse {
  assertExactScope("Handoff", scope, [response.handoff]);
  if (response.journey) assertExactScope("ProspectJourney", scope, [response.journey]);
  if (response.handoff.journey_id !== (response.journey?.id ?? null)) {
    throw new Error("Handoff 命令回执与 Journey 引用不一致，已停止更新界面。");
  }
  return response;
}

export async function acceptGrowthHandoff(
  handoffId: string,
  scope: PortfolioDashboard["scope"],
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<HandoffCommandResponse> {
  const response = await postGrowthCommand<HandoffCommandResponse>(
    `/handoffs/${handoffId}/accept?${modeScopeQuery(scope)}`,
    { body: {}, idempotencyKey, signal },
  );
  return validateHandoffCommandResponse(response, scope);
}

export async function resolveGrowthHandoff(
  handoffId: string,
  scope: PortfolioDashboard["scope"],
  action: HandoffResolutionAction,
  idempotencyKey: string,
  signal?: AbortSignal,
): Promise<HandoffCommandResponse> {
  const response = await postGrowthCommand<HandoffCommandResponse>(
    `/handoffs/${handoffId}/resolve?${modeScopeQuery(scope)}`,
    { body: { action }, idempotencyKey, signal },
  );
  return validateHandoffCommandResponse(response, scope);
}

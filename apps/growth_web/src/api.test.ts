import { afterEach, beforeEach, expect, test, vi } from "vitest";

import {
  acceptGrowthHandoff,
  authorizeLiveResearchMandate,
  clearGrowthSession,
  getBudgetStatusView,
  getGrowthControlPlaneView,
  getGrowthPortfolioView,
  getGrowthSessionSnapshot,
  getJourneyOperationsView,
  getProspectJourneyInspection,
  getProviderHealthView,
  growthApiRequest,
  loginGrowth,
  onGrowthAuthenticationExpired,
  patchGrowthDraft,
  postGrowthCommand,
  resolveGrowthHandoff,
  setGrowthOrganization,
} from "./api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function cursorPage<T>(
  count: number,
  results: T[],
  nextCursor: string | null,
  returnedCount = results.length,
) {
  return {
    count,
    limit: 1,
    returned_count: returnedCount,
    next_cursor: nextCursor,
    results,
  };
}

beforeEach(() => {
  clearGrowthSession();
  setGrowthOrganization("organization-test");
});

afterEach(() => {
  clearGrowthSession();
  vi.unstubAllGlobals();
});

test("reads every scenario and opportunity cursor page without dropping query parameters", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(input.toString(), "http://growth.test");
    const cursor = url.searchParams.get("cursor");

    if (url.pathname.endsWith("/simulation-scenarios")) {
      expect(url.searchParams.get("execution_mode")).toBe("DRY_RUN");
      return cursor === null
        ? jsonResponse(
            cursorPage(
              2,
              [{ id: "scenario-draft", execution_mode: "DRY_RUN", status: "DRAFT" }],
              "scenario-page-2",
            ),
          )
        : jsonResponse(
            cursorPage(
              3,
              [{ id: "scenario-active", execution_mode: "DRY_RUN", status: "ACTIVE" }],
              null,
            ),
          );
    }

    if (url.pathname.endsWith("/portfolio/dashboard")) {
      expect(url.searchParams.get("scenario_id")).toBe("scenario-active");
      return jsonResponse({ marker: "dashboard" });
    }

    if (url.pathname.endsWith("/opportunity-backlog")) {
      expect(url.searchParams.get("execution_mode")).toBe("DRY_RUN");
      expect(url.searchParams.get("scenario_id")).toBe("scenario-active");
      return cursor === null
        ? jsonResponse(cursorPage(2, [{ id: "opportunity-1" }], "backlog-page-2"))
        : jsonResponse(cursorPage(2, [{ id: "opportunity-2" }], null));
    }

    throw new Error(`Unexpected request: ${url.pathname}${url.search}`);
  });
  vi.stubGlobal("fetch", fetchMock);

  const portfolio = await getGrowthPortfolioView();

  expect(portfolio.opportunities.map((item) => item.id)).toEqual([
    "opportunity-1",
    "opportunity-2",
  ]);
  expect(fetchMock).toHaveBeenCalledTimes(5);
});

test("rejects a repeated pagination cursor", async () => {
  let pageNumber = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => {
      pageNumber += 1;
      return jsonResponse(
        cursorPage(3, [{ id: `scenario-${pageNumber}`, status: "DRAFT" }], "repeated-cursor"),
      );
    }),
  );

  await expect(getGrowthPortfolioView()).rejects.toThrow("重复分页游标");
});

test("rejects a page whose returned count differs from its result length", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () =>
      jsonResponse(cursorPage(1, [{ id: "scenario-1", status: "ACTIVE" }], null, 2)),
    ),
  );

  await expect(getGrowthPortfolioView()).rejects.toThrow("页内计数不一致");
});

test("selects the latest TeamRun only from the active RuntimeBinding", async () => {
  const requestedPaths: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input.toString(), "http://growth.test");
      requestedPaths.push(url.pathname);
      if (url.pathname.endsWith("/company-growth-teams/current/runtime")) {
        return jsonResponse({ runtime_binding: { id: "binding-active" } });
      }
      if (url.pathname.endsWith("/growth-mandates")) return jsonResponse([]);
      if (url.pathname.endsWith("/team-memory-records")) {
        expect(url.searchParams.get("execution_mode")).toBe("DRY_RUN");
        expect(url.searchParams.get("scenario_id")).toBe("scenario-active");
        return jsonResponse([]);
      }
      if (url.pathname.endsWith("/team-runs")) {
        return jsonResponse([
          {
            id: "run-old-binding",
            runtime_binding_id: "binding-old",
            created_at: "2026-08-06T03:00:00Z",
          },
          {
            id: "run-active",
            runtime_binding_id: "binding-active",
            created_at: "2026-08-06T02:00:00Z",
          },
        ]);
      }
      if (url.pathname.endsWith("/team-runs/run-active/work-items")) {
        return jsonResponse([]);
      }
      throw new Error(`Unexpected request: ${url.pathname}`);
    }),
  );

  const result = await getGrowthControlPlaneView();

  expect(result.latestTeamRun?.id).toBe("run-active");
  expect(requestedPaths).toContain("/api/v1/growth/team-runs/run-active/work-items");
  expect(requestedPaths).not.toContain("/api/v1/growth/team-runs/run-old-binding/work-items");
});

test("binds every Journey read to the exact execution mode and scenario", async () => {
  const seenResources: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input.toString(), "http://growth.test");
      expect(url.searchParams.get("execution_mode")).toBe("DRY_RUN");
      expect(url.searchParams.get("scenario_id")).toBe("scenario-journey-v1");
      seenResources.push(url.pathname.split("/").at(-1) ?? "");
      if (url.pathname.endsWith("/search-rounds/latest-strategy")) {
        return jsonResponse({ latest: null });
      }
      return jsonResponse(cursorPage(0, [], null));
    }),
  );

  const result = await getJourneyOperationsView({
    execution_mode: "DRY_RUN",
    simulation: true,
    scenario_id: "scenario-journey-v1",
  });

  expect(seenResources.sort()).toEqual(
    [
      "autopilot-campaigns",
      "growth-programs",
      "handoffs",
      "latest-strategy",
      "market-experiments",
      "prospect-journeys",
    ].sort(),
  );
  expect(result).toEqual({
    experiments: [],
    graduationDecisions: [],
    programs: [],
    campaigns: [],
    journeys: [],
    handoffs: [],
    latestStrategy: null,
  });
});

test("exposes the latest LIVE strategy decision read-only with the journeys view", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input.toString(), "http://growth.test");
      expect(url.searchParams.get("execution_mode")).toBe("LIVE");
      if (url.pathname.endsWith("/search-rounds/latest-strategy")) {
        return jsonResponse({
          latest: {
            search_run_id: "run-live-round-1",
            round_number: 1,
            run_status: "FAILED",
            action: "INCONCLUSIVE",
            reason_codes: ["SEARCH_ATTEMPTS_EXHAUSTED"],
            decision_input_hash: "sha256:input",
            decision_hash: "sha256:decision",
            next_query_strategy_hash: null,
            next_scheduled_for: null,
            evaluated_at: "2026-08-08T02:15:00Z",
          },
        });
      }
      return jsonResponse(cursorPage(0, [], null));
    }),
  );

  const result = await getJourneyOperationsView({
    execution_mode: "LIVE",
    simulation: false,
    scenario_id: null,
  });

  expect(result.latestStrategy?.action).toBe("INCONCLUSIVE");
  expect(result.latestStrategy?.reason_codes).toEqual(["SEARCH_ATTEMPTS_EXHAUSTED"]);
  expect(result.latestStrategy?.next_query_strategy_hash).toBeNull();
});

test("fails closed before Journey fetch when simulated scope has no scenario", async () => {
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);

  await expect(
    getJourneyOperationsView({
      execution_mode: "DRY_RUN",
      simulation: true,
      scenario_id: null,
    }),
  ).rejects.toThrow("模拟模式缺少 Scenario");
  expect(fetchMock).not.toHaveBeenCalled();
});

test("treats an unevaluated experiment as having no graduation decision", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/market-experiments")) {
        return jsonResponse(
          cursorPage(
            1,
            [
              {
                id: "experiment-running",
                execution_mode: "DRY_RUN",
                simulation: true,
                scenario_id: "scenario-slice4",
                created_at: "2026-08-06T00:00:00Z",
              },
            ],
            null,
          ),
        );
      }
      if (url.pathname.endsWith("/graduation-decision")) {
        return new Response(null, { status: 404 });
      }
      return jsonResponse(cursorPage(0, [], null));
    }),
  );

  const result = await getJourneyOperationsView({
    execution_mode: "DRY_RUN",
    simulation: true,
    scenario_id: "scenario-slice4",
  });

  expect(result.experiments).toHaveLength(1);
  expect(result.graduationDecisions).toEqual([]);
});

test("rejects a Program or decision returned from another Scenario", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/growth-programs")) {
        return jsonResponse(
          cursorPage(
            1,
            [
              {
                id: "program-wrong-scope",
                execution_mode: "DRY_RUN",
                simulation: true,
                scenario_id: "scenario-other",
                created_at: "2026-08-06T00:00:00Z",
              },
            ],
            null,
          ),
        );
      }
      return jsonResponse(cursorPage(0, [], null));
    }),
  );

  await expect(
    getJourneyOperationsView({
      execution_mode: "DRY_RUN",
      simulation: true,
      scenario_id: "scenario-slice4",
    }),
  ).rejects.toThrow("GrowthProgram 返回了不属于当前模式或 Scenario 的数据");
});

test("refreshes concurrent 401 responses once and retries with the new access token", async () => {
  let refreshCalls = 0;
  const protectedAttempts = new Map<string, number>();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      const headers = new Headers(init?.headers);
      if (url.pathname.endsWith("/auth/token")) {
        return jsonResponse({ access: "expired-access", refresh: "refresh-token" });
      }
      if (url.pathname.endsWith("/auth/refresh")) {
        refreshCalls += 1;
        expect(JSON.parse(String(init?.body))).toEqual({ refresh: "refresh-token" });
        return jsonResponse({ access: "renewed-access" });
      }
      const attempts = (protectedAttempts.get(url.pathname) ?? 0) + 1;
      protectedAttempts.set(url.pathname, attempts);
      expect(headers.get("X-Organization-ID")).toBe("organization-test");
      if (headers.get("Authorization") === "Bearer expired-access") {
        return jsonResponse({ code: "token_not_valid" }, 401);
      }
      expect(headers.get("Authorization")).toBe("Bearer renewed-access");
      return jsonResponse({ path: url.pathname, attempts });
    }),
  );

  await loginGrowth("owner", "secret");
  setGrowthOrganization("organization-test");
  const results = await Promise.all([
    growthApiRequest<{ path: string }>("/protected-a"),
    growthApiRequest<{ path: string }>("/protected-b"),
  ]);

  expect(refreshCalls).toBe(1);
  expect(results.map((item) => item.path).sort()).toEqual(
    ["/api/v1/growth/protected-a", "/api/v1/growth/protected-b"].sort(),
  );
});

test("clears the session and emits one explicit expiry event when token refresh fails", async () => {
  const expiredListener = vi.fn();
  const unsubscribe = onGrowthAuthenticationExpired(expiredListener);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/auth/token")) {
        return jsonResponse({ access: "expired-access", refresh: "expired-refresh" });
      }
      if (url.pathname.endsWith("/auth/refresh")) {
        return jsonResponse({ code: "token_not_valid" }, 401);
      }
      return jsonResponse({ code: "token_not_valid" }, 401);
    }),
  );

  try {
    await loginGrowth("owner", "secret");
    setGrowthOrganization("organization-test");
    await expect(growthApiRequest("/protected-resource")).rejects.toMatchObject({
      status: 401,
      code: "authentication_expired",
    });

    expect(expiredListener).toHaveBeenCalledTimes(1);
    expect(getGrowthSessionSnapshot()).toEqual({
      authenticated: false,
      organizationId: null,
    });
  } finally {
    unsubscribe();
  }
});

test("adds organization, idempotency, and If-Match headers to typed writes", async () => {
  const requests: Array<{ path: string; method: string; headers: Headers; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      requests.push({
        path: new URL(input.toString(), "http://growth.test").pathname,
        method: init?.method ?? "GET",
        headers: new Headers(init?.headers),
        body: init?.body ? JSON.parse(String(init.body)) : null,
      });
      return jsonResponse({ ok: true });
    }),
  );

  await postGrowthCommand("/growth-mandates/mandate-1/authorize-and-start", {
    idempotencyKey: "authorize-mandate-1",
  });
  await patchGrowthDraft("/growth-mandates/mandate-1", {
    body: { daily_delivery_limit: 5 },
    version: 3,
  });

  expect(requests).toHaveLength(2);
  expect(requests[0]).toMatchObject({
    path: "/api/v1/growth/growth-mandates/mandate-1/authorize-and-start",
    method: "POST",
    body: {},
  });
  expect(requests[0].headers.get("X-Organization-ID")).toBe("organization-test");
  expect(requests[0].headers.get("Idempotency-Key")).toBe("authorize-mandate-1");
  expect(requests[1]).toMatchObject({
    path: "/api/v1/growth/growth-mandates/mandate-1",
    method: "PATCH",
    body: { daily_delivery_limit: 5 },
  });
  expect(requests[1].headers.get("If-Match")).toBe('"3"');
});

test("authorizes LIVE research through its empty-body endpoint without using DRY_RUN start", async () => {
  const requests: Array<{ path: string; method: string; headers: Headers; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      requests.push({
        path: new URL(input.toString(), "http://growth.test").pathname,
        method: init?.method ?? "GET",
        headers: new Headers(init?.headers),
        body: init?.body ? JSON.parse(String(init.body)) : null,
      });
      return jsonResponse({
        mandate: { id: "live-mandate-1", execution_mode: "LIVE" },
        runtime_binding: { id: "live-binding-1", execution_mode: "LIVE" },
        command: { id: "live-command-1", status: "PENDING" },
        team_run_ref: "team-run:live-1",
        runtime_lane: "AGENT_LED_LIVE_RESEARCH_V2",
      });
    }),
  );

  const result = await authorizeLiveResearchMandate(
    "live-mandate-1",
    "authorize-live-research-1",
  );

  expect(result.runtime_lane).toBe("AGENT_LED_LIVE_RESEARCH_V2");
  expect(result.runtime_binding.execution_mode).toBe("LIVE");
  expect(requests).toHaveLength(1);
  expect(requests[0]).toMatchObject({
    path: "/api/v1/growth/growth-mandates/live-mandate-1/authorize-live-research",
    method: "POST",
    body: {},
  });
  expect(requests[0].headers.get("Idempotency-Key")).toBe("authorize-live-research-1");
  expect(requests[0].path).not.toContain("authorize-and-start");
});

test("fails closed before sending a business request without organization context", async () => {
  clearGrowthSession();
  const fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);

  await expect(growthApiRequest("/growth-mandates")).rejects.toMatchObject({
    code: "organization_context_required",
  });
  expect(fetchMock).not.toHaveBeenCalled();
});

test("reads a scoped Journey inspection and sends idempotent Handoff commands", async () => {
  const scope = {
    execution_mode: "DRY_RUN" as const,
    simulation: true,
    scenario_id: "scenario-journey-v1",
  };
  const summary = {
    id: "journey-1",
    execution_mode: "DRY_RUN",
    simulation: true,
    scenario_id: "scenario-journey-v1",
    status: "REVIEW",
  };
  const handoff = {
    id: "handoff-1",
    execution_mode: "DRY_RUN",
    simulation: true,
    scenario_id: "scenario-journey-v1",
    journey_id: "journey-1",
    status: "OPEN",
  };
  const writes: Array<{ path: string; headers: Headers; body: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input.toString(), "http://growth.test");
      expect(url.searchParams.get("execution_mode")).toBe("DRY_RUN");
      expect(url.searchParams.get("scenario_id")).toBe("scenario-journey-v1");
      if (url.pathname.endsWith("/prospect-journeys/journey-1")) {
        return jsonResponse({
          ...summary,
          evidence_refs: [],
          evidence_objects: [],
          gate_results: [],
          score_components: [],
          channel_endpoints: [],
          page_versions: [],
          message_versions: [],
          policy_decisions: [],
          delivery_attempts: [],
          engagement_events: [],
          followup_schedules: [],
          handoffs: [handoff],
        });
      }
      if (url.pathname.endsWith("/prospect-journeys/journey-1/timeline")) {
        return jsonResponse([
          {
            resource_type: "JOURNEY",
            resource_id: "journey-1",
            occurred_at: "2026-08-06T01:00:00Z",
            resource: summary,
          },
          {
            resource_type: "HANDOFF",
            resource_id: "handoff-1",
            occurred_at: "2026-08-06T02:00:00Z",
            resource: handoff,
          },
        ]);
      }
      writes.push({
        path: url.pathname,
        headers: new Headers(init?.headers),
        body: init?.body ? JSON.parse(String(init.body)) : null,
      });
      const accepted = url.pathname.endsWith("/accept");
      return jsonResponse({
        handoff: { ...handoff, status: accepted ? "ACCEPTED" : "RESOLVED" },
        journey: { ...summary, status: accepted ? "REVIEW" : "SCREENING" },
        replayed: false,
      });
    }),
  );

  const inspection = await getProspectJourneyInspection("journey-1", scope);
  const accepted = await acceptGrowthHandoff("handoff-1", scope, "accept-handoff-1");
  const resolved = await resolveGrowthHandoff(
    "handoff-1",
    scope,
    "RESUME_SCREENING",
    "resolve-handoff-1",
  );

  expect(inspection.timeline.map((entry) => entry.resource_type)).toEqual(["JOURNEY", "HANDOFF"]);
  expect(accepted.handoff.status).toBe("ACCEPTED");
  expect(resolved.journey?.status).toBe("SCREENING");
  expect(writes.map((request) => request.path)).toEqual([
    "/api/v1/growth/handoffs/handoff-1/accept",
    "/api/v1/growth/handoffs/handoff-1/resolve",
  ]);
  expect(writes[0].body).toEqual({});
  expect(writes[1].body).toEqual({ action: "RESUME_SCREENING" });
  expect(writes[0].headers.get("Idempotency-Key")).toBe("accept-handoff-1");
  expect(writes[1].headers.get("Idempotency-Key")).toBe("resolve-handoff-1");
});

test("rejects an unstable Journey timeline before presentation", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input.toString(), "http://growth.test");
      if (url.pathname.endsWith("/timeline")) {
        return jsonResponse([
          {
            resource_type: "HANDOFF",
            resource_id: "handoff-late",
            occurred_at: "2026-08-06T02:00:00Z",
            resource: {},
          },
          {
            resource_type: "JOURNEY",
            resource_id: "journey-early",
            occurred_at: "2026-08-06T01:00:00Z",
            resource: {},
          },
        ]);
      }
      return jsonResponse({
        id: "journey-1",
        execution_mode: "DRY_RUN",
        simulation: true,
        scenario_id: "scenario-journey-v1",
      });
    }),
  );

  await expect(
    getProspectJourneyInspection("journey-1", {
      execution_mode: "DRY_RUN",
      simulation: true,
      scenario_id: "scenario-journey-v1",
    }),
  ).rejects.toThrow("Journey 时间线顺序不稳定");
});

test("reads provider health and budget status with the exact mode scope", async () => {
  const seen: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(input.toString(), "http://growth.test");
    seen.push(`${url.pathname}${url.search}`);
    if (url.pathname.endsWith("/provider-health")) {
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
        recent_receipts: [],
      });
    }
    if (url.pathname.endsWith("/budget-status")) {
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
    throw new Error(`Unexpected request: ${url.pathname}${url.search}`);
  });
  vi.stubGlobal("fetch", fetchMock);

  const scope = {
    execution_mode: "DRY_RUN" as const,
    simulation: true,
    scenario_id: "scenario-live-shadow",
  };
  const health = await getProviderHealthView(scope);
  const budget = await getBudgetStatusView(scope);

  expect(health.providers[0]?.provider_id).toBe("simulation-channel-v1");
  expect(health.runtime.healthy).toBe(true);
  expect(budget.budget_state).toBe("OK");
  expect(budget.reserved_total).toBe("0.10");
  expect(seen).toEqual([
    "/api/v1/growth/provider-health?execution_mode=DRY_RUN&scenario_id=scenario-live-shadow",
    "/api/v1/growth/budget-status?execution_mode=DRY_RUN&scenario_id=scenario-live-shadow",
  ]);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

#!/usr/bin/env bash

set -Eeuo pipefail

repo_dir="$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)"
compose_file="$repo_dir/infra/docker/compose.yaml"
growth_database_name="${GROWTH_MODE_DATABASE_NAME:-showra_growth}"

if [[ ! "$growth_database_name" =~ ^[a-z][a-z0-9_]{0,62}$ ]]; then
  echo "GROWTH_MODE_DATABASE_NAME 不是安全的 PostgreSQL 标识符：$growth_database_name" >&2
  exit 2
fi

docker compose -f "$compose_file" exec -T postgres \
  psql -X -v ON_ERROR_STOP=1 -U showra -d "$growth_database_name" <<'SQL'
BEGIN;
SELECT pg_advisory_xact_lock(hashtext('showra-growth-mode-isolation-check'));

DO $$
DECLARE
  missing_roles text[];
  unsafe_roles text[];
BEGIN
  SELECT array_agg(expected.role_name ORDER BY expected.role_name)
    INTO missing_roles
    FROM (
      VALUES
        ('showra_growth_dry_run'),
        ('showra_growth_sandbox'),
        ('showra_growth_live'),
        ('showra_growth_live_shadow_network'),
        ('showra_growth_live_shadow_ledger'),
        ('showra_growth_live_shadow_broker')
    ) AS expected(role_name)
    LEFT JOIN pg_catalog.pg_roles AS actual
      ON actual.rolname = expected.role_name
   WHERE actual.rolname IS NULL;
  IF missing_roles IS NOT NULL THEN
    RAISE EXCEPTION 'Growth mode roles are missing: %', missing_roles;
  END IF;

  SELECT array_agg(rolname ORDER BY rolname)
    INTO unsafe_roles
    FROM pg_catalog.pg_roles
   WHERE rolname IN (
     'showra_growth_dry_run',
     'showra_growth_sandbox',
     'showra_growth_live',
     'showra_growth_live_shadow_network',
     'showra_growth_live_shadow_ledger',
     'showra_growth_live_shadow_broker'
   )
     AND (
       rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR
       rolreplication OR rolbypassrls OR NOT rolcanlogin
     );
  IF unsafe_roles IS NOT NULL THEN
    RAISE EXCEPTION 'Growth mode roles are not fail-closed: %', unsafe_roles;
  END IF;
END $$;

DO $$
DECLARE
  broker_callable_surface text[];
BEGIN
  -- Slice 7 adds a deliberately tiny Broker B schema.  Once it exists, every
  -- startup/CI isolation check must prove that the direct broker login can
  -- reach exactly the three RPCs and no other callable routine through any
  -- effective ACL path.
  IF pg_catalog.to_regnamespace('growth_live_shadow_broker_v2') IS NOT NULL THEN
    IF pg_catalog.has_schema_privilege(
         'showra_growth_live_shadow_broker', 'public', 'USAGE'
       )
       OR NOT pg_catalog.has_schema_privilege(
         'showra_growth_live_shadow_broker',
         'growth_live_shadow_broker_v2',
         'USAGE'
       )
       OR pg_catalog.has_schema_privilege(
         'showra_growth_live_shadow_broker',
         'growth_live_shadow_broker_v2',
         'CREATE'
       ) THEN
      RAISE EXCEPTION 'LIVE Shadow Broker schema authority is not fail-closed';
    END IF;

    SELECT array_agg(
             format('%I.%I:%s', namespace.nspname, procedure.proname,
                    procedure.prokind)
             ORDER BY namespace.nspname, procedure.proname, procedure.prokind
           )
      INTO broker_callable_surface
      FROM pg_catalog.pg_proc AS procedure
      JOIN pg_catalog.pg_namespace AS namespace
        ON namespace.oid = procedure.pronamespace
     WHERE namespace.nspname !~ '^pg_'
       AND namespace.nspname <> 'information_schema'
       AND pg_catalog.has_schema_privilege(
             'showra_growth_live_shadow_broker', namespace.oid, 'USAGE'
           )
       AND pg_catalog.has_function_privilege(
             'showra_growth_live_shadow_broker', procedure.oid, 'EXECUTE'
           );
    IF broker_callable_surface IS DISTINCT FROM ARRAY[
         'growth_live_shadow_broker_v2.growth_broker_claim_network_dispatch_v2:f',
         'growth_live_shadow_broker_v2.growth_broker_issue_network_dispatch_envelope_v2:f',
         'growth_live_shadow_broker_v2.growth_broker_start_network_dispatch_v2:f'
       ]::text[] THEN
      RAISE EXCEPTION 'LIVE Shadow Broker callable surface drifted: %',
        broker_callable_surface;
    END IF;
  END IF;
END $$;

INSERT INTO organizations_organization (
  id, created_at, updated_at, name, slug, type, status
) VALUES
  (
    '00000000-0000-4000-8000-000000000001', now(), now(),
    'Growth DRY_RUN isolation probe', 'growth-mode-isolation-probe-dry',
    'PLATFORM', 'ACTIVE'
  ),
  (
    '00000000-0000-4000-8000-000000000002', now(), now(),
    'Growth SANDBOX isolation probe', 'growth-mode-isolation-probe-sandbox',
    'PLATFORM', 'ACTIVE'
  ),
  (
    '00000000-0000-4000-8000-000000000003', now(), now(),
    'Growth LIVE isolation probe', 'growth-mode-isolation-probe-live',
    'PLATFORM', 'ACTIVE'
  );

INSERT INTO teams_companygrowthteam (
  id, created_at, updated_at, status, agent_roster_version,
  last_event_cursor, last_progress_at, next_wake_at, pause_reason,
  degraded_reason, version, active_runtime_binding_id, last_team_run_id,
  organization_id
) VALUES
  (
    '00000000-0000-4000-8000-000000000101', now(), now(), 'READY',
    'mode-isolation-probe-v1', '', NULL, NULL, '', '', 1, NULL, NULL,
    '00000000-0000-4000-8000-000000000001'
  ),
  (
    '00000000-0000-4000-8000-000000000102', now(), now(), 'READY',
    'mode-isolation-probe-v1', '', NULL, NULL, '', '', 1, NULL, NULL,
    '00000000-0000-4000-8000-000000000002'
  ),
  (
    '00000000-0000-4000-8000-000000000103', now(), now(), 'READY',
    'mode-isolation-probe-v1', '', NULL, NULL, '', '', 1, NULL, NULL,
    '00000000-0000-4000-8000-000000000003'
  );

INSERT INTO teams_growthmandate (
  id, created_at, updated_at, execution_mode, correlation_id,
  portfolio_scope, allowed_product_ids, excluded_product_ids, allowed_regions,
  blocked_regions, blocked_industries, allowed_account_types, allowed_channels,
  daily_delivery_limit, total_budget, budget_period, max_followups,
  allowed_claim_policy, handoff_rules, allow_auto_create_experiment,
  allow_auto_promote, max_active_experiments, max_active_programs,
  experiment_budget_cap, program_budget_cap, effective_from, expires_at,
  status, version, activated_at, activated_by_id, company_growth_team_id,
  organization_id, supersedes_id
) VALUES
  (
    '00000000-0000-4000-8000-000000000201', now(), now(), 'DRY_RUN',
    '00000000-0000-4000-8000-000000000401', '{}'::jsonb, NULL, '[]'::jsonb,
    '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb,
    0, 100, 'MANDATE', 0, '{}'::jsonb, '{}'::jsonb, false, false, 1, 1,
    0, 0, now(), NULL, 'ACTIVE', 1, now(), NULL,
    '00000000-0000-4000-8000-000000000101',
    '00000000-0000-4000-8000-000000000001', NULL
  ),
  (
    '00000000-0000-4000-8000-000000000202', now(), now(), 'SANDBOX',
    '00000000-0000-4000-8000-000000000402', '{}'::jsonb, NULL, '[]'::jsonb,
    '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb,
    0, 100, 'MANDATE', 0, '{}'::jsonb, '{}'::jsonb, false, false, 1, 1,
    0, 0, now(), NULL, 'ACTIVE', 1, now(), NULL,
    '00000000-0000-4000-8000-000000000102',
    '00000000-0000-4000-8000-000000000002', NULL
  ),
  (
    '00000000-0000-4000-8000-000000000203', now(), now(), 'LIVE',
    '00000000-0000-4000-8000-000000000403', '{}'::jsonb, NULL, '[]'::jsonb,
    '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb,
    0, 100, 'MANDATE', 0, '{}'::jsonb, '{}'::jsonb, false, false, 1, 1,
    0, 0, now(), NULL, 'ACTIVE', 1, now(), NULL,
    '00000000-0000-4000-8000-000000000103',
    '00000000-0000-4000-8000-000000000003', NULL
  );

INSERT INTO team_runtime_teamruntimebinding (
  id, created_at, updated_at, execution_mode, correlation_id, simulation,
  scenario_id, activation_epoch, scenario_version, scenario_content_hash,
  execution_profile, mandate_version, temporal_namespace, task_queue,
  workflow_id, latest_workflow_run_id, generation, desired_state,
  observed_state, last_domain_revision, last_event_id, last_heartbeat_at,
  started_at, stopped_at, mandate_id, organization_id, team_id
) VALUES
  (
    '00000000-0000-4000-8000-000000000301', now(), now(), 'DRY_RUN',
    '00000000-0000-4000-8000-000000000401', false, NULL, 1, NULL, '',
    'RUNTIME_PROBE', 1, 'mode-isolation-probe', 'mode-isolation-probe-dry',
    'mode-isolation-probe-dry', '', 1, 'RUNNING', 'PROVISIONED', 0,
    NULL, NULL, NULL, NULL,
    '00000000-0000-4000-8000-000000000201',
    '00000000-0000-4000-8000-000000000001',
    '00000000-0000-4000-8000-000000000101'
  ),
  (
    '00000000-0000-4000-8000-000000000302', now(), now(), 'SANDBOX',
    '00000000-0000-4000-8000-000000000402', true,
    '00000000-0000-4000-8000-000000000502', 1, 1, 'sandbox-probe-hash',
    'SANDBOX_CONTROLLED', 1, 'mode-isolation-probe',
    'mode-isolation-probe-sandbox', 'mode-isolation-probe-sandbox', '', 1,
    'RUNNING', 'PROVISIONED', 0, NULL, NULL, NULL, NULL,
    '00000000-0000-4000-8000-000000000202',
    '00000000-0000-4000-8000-000000000002',
    '00000000-0000-4000-8000-000000000102'
  ),
  (
    '00000000-0000-4000-8000-000000000303', now(), now(), 'LIVE',
    '00000000-0000-4000-8000-000000000403', false, NULL, 1, NULL, '',
    'LIVE_ACTIVE', 1, 'mode-isolation-probe', 'mode-isolation-probe-live',
    'mode-isolation-probe-live', '', 1, 'RUNNING', 'PROVISIONED', 0,
    NULL, NULL, NULL, NULL,
    '00000000-0000-4000-8000-000000000203',
    '00000000-0000-4000-8000-000000000003',
    '00000000-0000-4000-8000-000000000103'
  );

INSERT INTO team_runtime_teamrun (
  id, created_at, updated_at, execution_mode, correlation_id, simulation,
  scenario_id, trigger_type, mandate_version, portfolio_snapshot_id,
  input_cursor, limits, status, outcome, child_workflow_id,
  child_workflow_run_id, usage, recovery_count, result_refs, error_code,
  deadline_at, started_at, completed_at, mandate_id, organization_id,
  team_id, trigger_event_id, runtime_binding_id
) VALUES
  (
    '00000000-0000-4000-8000-000000000701', now(), now(), 'DRY_RUN',
    '00000000-0000-4000-8000-000000000401', false, NULL, 'RUNTIME_PROBE',
    1, NULL, '', '{}'::jsonb, 'RUNNING', '', 'mode-isolation-run-dry', '',
    '{}'::jsonb, 0, '[]'::jsonb, '', now() + interval '10 minutes', now(),
    NULL, '00000000-0000-4000-8000-000000000201',
    '00000000-0000-4000-8000-000000000001',
    '00000000-0000-4000-8000-000000000101', NULL,
    '00000000-0000-4000-8000-000000000301'
  ),
  (
    '00000000-0000-4000-8000-000000000702', now(), now(), 'SANDBOX',
    '00000000-0000-4000-8000-000000000402', true,
    '00000000-0000-4000-8000-000000000502', 'RUNTIME_PROBE', 1, NULL, '',
    '{}'::jsonb, 'RUNNING', '', 'mode-isolation-run-sandbox', '', '{}'::jsonb,
    0, '[]'::jsonb, '', now() + interval '10 minutes', now(), NULL,
    '00000000-0000-4000-8000-000000000202',
    '00000000-0000-4000-8000-000000000002',
    '00000000-0000-4000-8000-000000000102', NULL,
    '00000000-0000-4000-8000-000000000302'
  ),
  (
    '00000000-0000-4000-8000-000000000703', now(), now(), 'LIVE',
    '00000000-0000-4000-8000-000000000403', false, NULL, 'RUNTIME_PROBE',
    1, NULL, '', '{}'::jsonb, 'RUNNING', '', 'mode-isolation-run-live', '',
    '{}'::jsonb, 0, '[]'::jsonb, '', now() + interval '10 minutes', now(),
    NULL, '00000000-0000-4000-8000-000000000203',
    '00000000-0000-4000-8000-000000000003',
    '00000000-0000-4000-8000-000000000103', NULL,
    '00000000-0000-4000-8000-000000000303'
  );

INSERT INTO team_runtime_teamworkitem (
  id, created_at, updated_at, execution_mode, correlation_id, simulation,
  scenario_id, assigned_role, work_type, subject_type, subject_id, input_refs,
  required_artifact_schema, idempotency_key, priority, status, attempt_count,
  max_attempts, not_before, deadline_at, agent_definition_version,
  prompt_version, model_snapshot, toolset_version, output_artifact_ids,
  error_code, organization_id, parent_work_item_id, team_run_id
) VALUES
  (
    '00000000-0000-4000-8000-000000000801', now(), now(), 'DRY_RUN',
    '00000000-0000-4000-8000-000000000401', false, NULL, 'GROWTH_LEAD',
    'RUNTIME_PROBE', 'CompanyGrowthTeam',
    '00000000-0000-4000-8000-000000000101', '[]'::jsonb, '{}'::jsonb,
    'mode-isolation-work-dry', 100, 'RUNNING', 0, 1, now(),
    now() + interval '10 minutes', 'probe-v1', 'probe-v1', 'test-model-v1',
    'probe-v1', '[]'::jsonb, '', '00000000-0000-4000-8000-000000000001',
    NULL, '00000000-0000-4000-8000-000000000701'
  ),
  (
    '00000000-0000-4000-8000-000000000802', now(), now(), 'SANDBOX',
    '00000000-0000-4000-8000-000000000402', true,
    '00000000-0000-4000-8000-000000000502', 'GROWTH_LEAD', 'RUNTIME_PROBE',
    'CompanyGrowthTeam', '00000000-0000-4000-8000-000000000102',
    '[]'::jsonb, '{}'::jsonb, 'mode-isolation-work-sandbox', 100, 'RUNNING',
    0, 1, now(), now() + interval '10 minutes', 'probe-v1', 'probe-v1',
    'test-model-v1', 'probe-v1', '[]'::jsonb, '',
    '00000000-0000-4000-8000-000000000002', NULL,
    '00000000-0000-4000-8000-000000000702'
  ),
  (
    '00000000-0000-4000-8000-000000000803', now(), now(), 'LIVE',
    '00000000-0000-4000-8000-000000000403', false, NULL, 'GROWTH_LEAD',
    'RUNTIME_PROBE', 'CompanyGrowthTeam',
    '00000000-0000-4000-8000-000000000103', '[]'::jsonb, '{}'::jsonb,
    'mode-isolation-work-live', 100, 'RUNNING', 0, 1, now(),
    now() + interval '10 minutes', 'probe-v1', 'probe-v1', 'test-model-v1',
    'probe-v1', '[]'::jsonb, '', '00000000-0000-4000-8000-000000000003',
    NULL, '00000000-0000-4000-8000-000000000703'
  );

CREATE OR REPLACE PROCEDURE pg_temp.assert_growth_mode_isolation(
  p_mode text,
  p_organization_id uuid,
  p_team_id uuid,
  p_mandate_id uuid,
  p_binding_id uuid,
  p_team_run_id uuid,
  p_work_item_id uuid,
  p_valid_artifact_id uuid,
  p_bad_artifact_id uuid,
  p_other_binding_id uuid,
  p_other_team_run_id uuid,
  p_other_work_item_id uuid,
  p_simulation boolean,
  p_scenario_id uuid
)
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $procedure$
DECLARE
  changed_rows integer;
  visible_modes text[];
  bad_scenario_id constant uuid := '00000000-0000-4000-8000-000000000bad';
  bad_correlation_id constant uuid := '00000000-0000-4000-8000-000000000cab';
BEGIN
  SELECT array_agg(visible.execution_mode ORDER BY visible.execution_mode)
    INTO visible_modes
    FROM (
      SELECT execution_mode::text
        FROM public.teams_growthmandate
       WHERE id IN (
         '00000000-0000-4000-8000-000000000201',
         '00000000-0000-4000-8000-000000000202',
         '00000000-0000-4000-8000-000000000203'
       )
      UNION ALL
      SELECT execution_mode::text
        FROM public.team_runtime_teamruntimebinding
       WHERE id IN (
         '00000000-0000-4000-8000-000000000301',
         '00000000-0000-4000-8000-000000000302',
         '00000000-0000-4000-8000-000000000303'
       )
      UNION ALL
      SELECT execution_mode::text
        FROM public.team_runtime_teamrun
       WHERE id IN (
         '00000000-0000-4000-8000-000000000701',
         '00000000-0000-4000-8000-000000000702',
         '00000000-0000-4000-8000-000000000703'
       )
      UNION ALL
      SELECT execution_mode::text
        FROM public.team_runtime_teamworkitem
       WHERE id IN (
         '00000000-0000-4000-8000-000000000801',
         '00000000-0000-4000-8000-000000000802',
         '00000000-0000-4000-8000-000000000803'
       )
    ) AS visible;
  IF visible_modes IS DISTINCT FROM ARRAY[p_mode, p_mode, p_mode, p_mode] THEN
    RAISE EXCEPTION '% role saw unexpected mode-bound rows: %',
      p_mode, visible_modes;
  END IF;

  BEGIN
    UPDATE public.teams_growthmandate
       SET total_budget = total_budget + 1
     WHERE id = p_mandate_id;
    RAISE EXCEPTION '% role modified GrowthMandate budget', p_mode;
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;

  BEGIN
    UPDATE public.teams_companygrowthteam
       SET pause_reason = 'forbidden'
     WHERE id = p_team_id;
    RAISE EXCEPTION '% role modified shared CompanyGrowthTeam', p_mode;
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;

  BEGIN
    INSERT INTO public.audit_auditevent (
      id, created_at, updated_at, actor_type, actor_id, action, entity_type,
      entity_id, before, after, request_id, organization_id
    ) VALUES (
      p_bad_artifact_id, now(), now(), 'AI', 'mode-isolation-probe',
      'forbidden.audit', 'GrowthMandate', p_mandate_id, NULL, NULL, '',
      p_organization_id
    );
    RAISE EXCEPTION '% role inserted an unscoped AuditEvent', p_mode;
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;

  UPDATE public.team_runtime_teamruntimebinding
     SET last_heartbeat_at = now(), updated_at = now()
   WHERE id = p_binding_id;
  GET DIAGNOSTICS changed_rows = ROW_COUNT;
  IF changed_rows <> 1 THEN
    RAISE EXCEPTION '% role could not update its allowed binding state', p_mode;
  END IF;

  UPDATE public.team_runtime_teamrun
     SET usage = jsonb_build_object('mode_isolation_probe', p_mode),
         updated_at = now()
   WHERE id = p_team_run_id;
  GET DIAGNOSTICS changed_rows = ROW_COUNT;
  IF changed_rows <> 1 THEN
    RAISE EXCEPTION '% role could not update its allowed TeamRun state', p_mode;
  END IF;

  UPDATE public.team_runtime_teamworkitem
     SET output_artifact_ids = '[]'::jsonb, updated_at = now()
   WHERE id = p_work_item_id;
  GET DIAGNOSTICS changed_rows = ROW_COUNT;
  IF changed_rows <> 1 THEN
    RAISE EXCEPTION '% role could not update its allowed WorkItem state', p_mode;
  END IF;

  UPDATE public.team_runtime_teamruntimebinding
     SET last_heartbeat_at = now()
   WHERE id = p_other_binding_id;
  GET DIAGNOSTICS changed_rows = ROW_COUNT;
  IF changed_rows <> 0 THEN
    RAISE EXCEPTION '% role updated a cross-mode binding', p_mode;
  END IF;

  UPDATE public.team_runtime_teamrun
     SET usage = '{}'::jsonb
   WHERE id = p_other_team_run_id;
  GET DIAGNOSTICS changed_rows = ROW_COUNT;
  IF changed_rows <> 0 THEN
    RAISE EXCEPTION '% role updated a cross-mode TeamRun', p_mode;
  END IF;

  UPDATE public.team_runtime_teamworkitem
     SET output_artifact_ids = '[]'::jsonb
   WHERE id = p_other_work_item_id;
  GET DIAGNOSTICS changed_rows = ROW_COUNT;
  IF changed_rows <> 0 THEN
    RAISE EXCEPTION '% role updated a cross-mode WorkItem', p_mode;
  END IF;

  BEGIN
    UPDATE public.team_runtime_teamruntimebinding
       SET last_domain_revision = last_domain_revision + 1
     WHERE id = p_binding_id;
    RAISE EXCEPTION '% role updated control-plane last_domain_revision', p_mode;
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;

  BEGIN
    UPDATE public.team_runtime_teamruntimebinding
       SET execution_mode = 'LIVE'
     WHERE id = p_binding_id;
    RAISE EXCEPTION '% role changed immutable execution_mode', p_mode;
  EXCEPTION WHEN insufficient_privilege THEN
    NULL;
  END;

  INSERT INTO public.team_runtime_agentartifact (
    id, created_at, updated_at, execution_mode, correlation_id, simulation,
    scenario_id, producer_role, artifact_type, schema_version,
    structured_payload, source_refs, evidence_refs, epistemic_classification,
    model_snapshot, prompt_version, toolset_version, policy_version, status,
    reason_codes, content_hash, organization_id, team_run_id, work_item_id
  ) VALUES (
    p_valid_artifact_id, now(), now(), p_mode,
    CASE p_mode
      WHEN 'DRY_RUN' THEN '00000000-0000-4000-8000-000000000401'::uuid
      WHEN 'SANDBOX' THEN '00000000-0000-4000-8000-000000000402'::uuid
      ELSE '00000000-0000-4000-8000-000000000403'::uuid
    END,
    p_simulation, p_scenario_id, 'GROWTH_LEAD', 'RuntimeProbeArtifact', 'v1',
    '{}'::jsonb, '[]'::jsonb, '[]'::jsonb, 'UNKNOWN', 'test-model-v1',
    'probe-v1', 'probe-v1', 'probe-policy-v1', 'PRODUCED', '[]'::jsonb,
    'mode-isolation-valid-' || lower(p_mode), p_organization_id,
    p_team_run_id, p_work_item_id
  );

  SELECT array_agg(visible.execution_mode ORDER BY visible.execution_mode)
    INTO visible_modes
    FROM (
      SELECT execution_mode::text
        FROM public.team_runtime_agentartifact
       WHERE id IN (
         '00000000-0000-4000-8000-000000000901',
         '00000000-0000-4000-8000-000000000902',
         '00000000-0000-4000-8000-000000000903'
       )
    ) AS visible;
  IF visible_modes IS DISTINCT FROM ARRAY[p_mode] THEN
    RAISE EXCEPTION '% role saw unexpected Artifact modes: %',
      p_mode, visible_modes;
  END IF;

  -- A direct Worker INSERT must not forge the run/work-item simulation context.
  BEGIN
    INSERT INTO public.team_runtime_agentartifact (
      id, created_at, updated_at, execution_mode, correlation_id, simulation,
      scenario_id, producer_role, artifact_type, schema_version,
      structured_payload, source_refs, evidence_refs, epistemic_classification,
      model_snapshot, prompt_version, toolset_version, policy_version, status,
      reason_codes, content_hash, organization_id, team_run_id, work_item_id
    ) VALUES (
      p_bad_artifact_id, now(), now(), p_mode,
      CASE p_mode
        WHEN 'DRY_RUN' THEN '00000000-0000-4000-8000-000000000401'::uuid
        WHEN 'SANDBOX' THEN '00000000-0000-4000-8000-000000000402'::uuid
        ELSE '00000000-0000-4000-8000-000000000403'::uuid
      END,
      NOT p_simulation,
      CASE WHEN p_simulation THEN NULL ELSE bad_scenario_id END,
      'GROWTH_LEAD', 'RuntimeProbeArtifact', 'v1', '{}'::jsonb, '[]'::jsonb,
      '[]'::jsonb, 'UNKNOWN', 'test-model-v1', 'probe-v1', 'probe-v1',
      'probe-policy-v1', 'PRODUCED', '[]'::jsonb,
      'mode-isolation-bad-simulation-' || lower(p_mode), p_organization_id,
      p_team_run_id, p_work_item_id
    );
    RAISE EXCEPTION '% role inserted an Artifact with mismatched simulation', p_mode;
  EXCEPTION WHEN foreign_key_violation THEN
    NULL;
  END;

  -- Scenario equality is checked independently from the boolean simulation flag.
  BEGIN
    INSERT INTO public.team_runtime_agentartifact (
      id, created_at, updated_at, execution_mode, correlation_id, simulation,
      scenario_id, producer_role, artifact_type, schema_version,
      structured_payload, source_refs, evidence_refs, epistemic_classification,
      model_snapshot, prompt_version, toolset_version, policy_version, status,
      reason_codes, content_hash, organization_id, team_run_id, work_item_id
    ) VALUES (
      p_bad_artifact_id, now(), now(), p_mode,
      CASE p_mode
        WHEN 'DRY_RUN' THEN '00000000-0000-4000-8000-000000000401'::uuid
        WHEN 'SANDBOX' THEN '00000000-0000-4000-8000-000000000402'::uuid
        ELSE '00000000-0000-4000-8000-000000000403'::uuid
      END,
      p_simulation, bad_scenario_id, 'GROWTH_LEAD', 'RuntimeProbeArtifact',
      'v1', '{}'::jsonb, '[]'::jsonb, '[]'::jsonb, 'UNKNOWN',
      'test-model-v1', 'probe-v1', 'probe-v1', 'probe-policy-v1', 'PRODUCED',
      '[]'::jsonb, 'mode-isolation-bad-scenario-' || lower(p_mode),
      p_organization_id, p_team_run_id, p_work_item_id
    );
    RAISE EXCEPTION '% role inserted an Artifact with mismatched scenario', p_mode;
  EXCEPTION WHEN foreign_key_violation THEN
    NULL;
  END;

  BEGIN
    INSERT INTO public.team_runtime_agentartifact (
      id, created_at, updated_at, execution_mode, correlation_id, simulation,
      scenario_id, producer_role, artifact_type, schema_version,
      structured_payload, source_refs, evidence_refs, epistemic_classification,
      model_snapshot, prompt_version, toolset_version, policy_version, status,
      reason_codes, content_hash, organization_id, team_run_id, work_item_id
    ) VALUES (
      p_bad_artifact_id, now(), now(), p_mode, bad_correlation_id,
      p_simulation, p_scenario_id, 'GROWTH_LEAD', 'RuntimeProbeArtifact', 'v1',
      '{}'::jsonb, '[]'::jsonb, '[]'::jsonb, 'UNKNOWN', 'test-model-v1',
      'probe-v1', 'probe-v1', 'probe-policy-v1', 'PRODUCED', '[]'::jsonb,
      'mode-isolation-bad-correlation-' || lower(p_mode), p_organization_id,
      p_team_run_id, p_work_item_id
    );
    RAISE EXCEPTION '% role inserted an Artifact with mismatched correlation', p_mode;
  EXCEPTION WHEN foreign_key_violation THEN
    NULL;
  END;

  BEGIN
    INSERT INTO public.team_runtime_agentartifact (
      id, created_at, updated_at, execution_mode, correlation_id, simulation,
      scenario_id, producer_role, artifact_type, schema_version,
      structured_payload, source_refs, evidence_refs, epistemic_classification,
      model_snapshot, prompt_version, toolset_version, policy_version, status,
      reason_codes, content_hash, organization_id, team_run_id, work_item_id
    ) VALUES (
      p_bad_artifact_id, now(), now(), p_mode,
      CASE p_mode
        WHEN 'DRY_RUN' THEN '00000000-0000-4000-8000-000000000401'::uuid
        WHEN 'SANDBOX' THEN '00000000-0000-4000-8000-000000000402'::uuid
        ELSE '00000000-0000-4000-8000-000000000403'::uuid
      END,
      p_simulation, p_scenario_id, 'RISK_REVIEWER', 'RuntimeProbeArtifact',
      'v1', '{}'::jsonb, '[]'::jsonb, '[]'::jsonb, 'UNKNOWN',
      'test-model-v1', 'probe-v1', 'probe-v1', 'probe-policy-v1', 'PRODUCED',
      '[]'::jsonb, 'mode-isolation-bad-producer-' || lower(p_mode),
      p_organization_id, p_team_run_id, p_work_item_id
    );
    RAISE EXCEPTION '% role inserted an Artifact with mismatched producer_role', p_mode;
  EXCEPTION WHEN foreign_key_violation THEN
    NULL;
  END;

  BEGIN
    INSERT INTO public.team_runtime_agentartifact (
      id, created_at, updated_at, execution_mode, correlation_id, simulation,
      scenario_id, producer_role, artifact_type, schema_version,
      structured_payload, source_refs, evidence_refs, epistemic_classification,
      model_snapshot, prompt_version, toolset_version, policy_version, status,
      reason_codes, content_hash, organization_id, team_run_id, work_item_id
    ) VALUES (
      p_bad_artifact_id, now(), now(), p_mode,
      CASE p_mode
        WHEN 'DRY_RUN' THEN '00000000-0000-4000-8000-000000000401'::uuid
        WHEN 'SANDBOX' THEN '00000000-0000-4000-8000-000000000402'::uuid
        ELSE '00000000-0000-4000-8000-000000000403'::uuid
      END,
      p_simulation, p_scenario_id, 'GROWTH_LEAD', 'RuntimeProbeArtifact', 'v1',
      '{}'::jsonb, '[]'::jsonb, '[]'::jsonb, 'UNKNOWN', 'test-model-v1',
      'probe-v1', 'probe-v1', 'probe-policy-v1', 'PRODUCED', '[]'::jsonb,
      'mode-isolation-cross-mode-' || lower(p_mode), p_organization_id,
      p_other_team_run_id, p_other_work_item_id
    );
    RAISE EXCEPTION '% role inserted an Artifact against cross-mode parents', p_mode;
  EXCEPTION WHEN foreign_key_violation THEN
    NULL;
  END;
END
$procedure$;

-- Migration 0012 intentionally removes PUBLIC's default EXECUTE on new
-- routines.  Grant only this transaction-local probe to the three roles it
-- exercises; the procedure and grants disappear with the final ROLLBACK.
GRANT EXECUTE ON PROCEDURE pg_temp.assert_growth_mode_isolation(
  text, uuid, uuid, uuid, uuid, uuid, uuid, uuid, uuid, uuid, uuid, uuid,
  boolean, uuid
) TO
  showra_growth_dry_run,
  showra_growth_sandbox,
  showra_growth_live;

SET LOCAL ROLE showra_growth_dry_run;
CALL pg_temp.assert_growth_mode_isolation(
  'DRY_RUN',
  '00000000-0000-4000-8000-000000000001',
  '00000000-0000-4000-8000-000000000101',
  '00000000-0000-4000-8000-000000000201',
  '00000000-0000-4000-8000-000000000301',
  '00000000-0000-4000-8000-000000000701',
  '00000000-0000-4000-8000-000000000801',
  '00000000-0000-4000-8000-000000000901',
  '00000000-0000-4000-8000-000000000911',
  '00000000-0000-4000-8000-000000000302',
  '00000000-0000-4000-8000-000000000702',
  '00000000-0000-4000-8000-000000000802',
  false,
  NULL
);
RESET ROLE;

SET LOCAL ROLE showra_growth_sandbox;
CALL pg_temp.assert_growth_mode_isolation(
  'SANDBOX',
  '00000000-0000-4000-8000-000000000002',
  '00000000-0000-4000-8000-000000000102',
  '00000000-0000-4000-8000-000000000202',
  '00000000-0000-4000-8000-000000000302',
  '00000000-0000-4000-8000-000000000702',
  '00000000-0000-4000-8000-000000000802',
  '00000000-0000-4000-8000-000000000902',
  '00000000-0000-4000-8000-000000000912',
  '00000000-0000-4000-8000-000000000303',
  '00000000-0000-4000-8000-000000000703',
  '00000000-0000-4000-8000-000000000803',
  true,
  '00000000-0000-4000-8000-000000000502'
);
RESET ROLE;

SET LOCAL ROLE showra_growth_live;
CALL pg_temp.assert_growth_mode_isolation(
  'LIVE',
  '00000000-0000-4000-8000-000000000003',
  '00000000-0000-4000-8000-000000000103',
  '00000000-0000-4000-8000-000000000203',
  '00000000-0000-4000-8000-000000000303',
  '00000000-0000-4000-8000-000000000703',
  '00000000-0000-4000-8000-000000000803',
  '00000000-0000-4000-8000-000000000903',
  '00000000-0000-4000-8000-000000000913',
  '00000000-0000-4000-8000-000000000301',
  '00000000-0000-4000-8000-000000000701',
  '00000000-0000-4000-8000-000000000801',
  false,
  NULL
);
RESET ROLE;

DO $$
DECLARE
  valid_artifact_count integer;
BEGIN
  SELECT count(*)
    INTO valid_artifact_count
    FROM team_runtime_agentartifact
   WHERE id IN (
     '00000000-0000-4000-8000-000000000901',
     '00000000-0000-4000-8000-000000000902',
     '00000000-0000-4000-8000-000000000903'
   );
  IF valid_artifact_count <> 3 THEN
    RAISE EXCEPTION 'Expected three valid mode-scoped Artifacts, found %',
      valid_artifact_count;
  END IF;
END $$;

ROLLBACK;
SQL

printf '%s\n' \
  '✓ Growth DRY_RUN/SANDBOX/LIVE 角色可见性、最小写权限与 Artifact 上下文拒绝测试通过'

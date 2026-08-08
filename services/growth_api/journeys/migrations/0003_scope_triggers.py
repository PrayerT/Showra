from django.db import migrations

SCENARIO_SCOPE_TABLES = (
    "journeys_prospectjourney",
    "journeys_evidenceobject",
    "journeys_gateresult",
    "journeys_scorecomponent",
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_messageversion",
    "journeys_policydecisionrecord",
    "journeys_deliveryattempt",
    "journeys_engagementevent",
    "journeys_suppressionentry",
    "journeys_automationstoplatch",
    "journeys_followupschedule",
    "journeys_handoff",
    "journeys_budgetreservation",
    "journeys_frequencyreservation",
)

JOURNEY_SCOPE_TABLES = (
    "journeys_evidenceobject",
    "journeys_gateresult",
    "journeys_scorecomponent",
    "journeys_channelendpoint",
    "journeys_personalizedpageversion",
    "journeys_messageversion",
    "journeys_policydecisionrecord",
    "journeys_deliveryattempt",
    "journeys_engagementevent",
    "journeys_automationstoplatch",
    "journeys_followupschedule",
    "journeys_handoff",
    "journeys_budgetreservation",
    "journeys_frequencyreservation",
)

SPECIALIZED_SCOPE_TRIGGERS = (
    (
        "journeys_prospectjourney",
        "growth_prospect_journey_lineage",
        "growth_enforce_prospect_journey_lineage",
    ),
    (
        "journeys_personalizedpageversion",
        "growth_journey_page_lineage",
        "growth_enforce_journey_page_lineage",
    ),
    (
        "journeys_messageversion",
        "growth_journey_message_lineage",
        "growth_enforce_journey_message_lineage",
    ),
    (
        "journeys_deliveryattempt",
        "growth_journey_delivery_lineage",
        "growth_enforce_journey_delivery_lineage",
    ),
    (
        "journeys_budgetreservation",
        "growth_journey_budget_lineage",
        "growth_enforce_journey_budget_lineage",
    ),
    (
        "journeys_frequencyreservation",
        "growth_journey_frequency_lineage",
        "growth_enforce_journey_frequency_lineage",
    ),
    (
        "journeys_handoff",
        "growth_journey_handoff_subject",
        "growth_enforce_journey_handoff_subject",
    ),
)


SCOPE_FUNCTION_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_journey_scenario_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND ROW(
        OLD.organization_id,
        OLD.execution_mode,
        OLD.simulation,
        OLD.scenario_id
    ) IS DISTINCT FROM ROW(
        NEW.organization_id,
        NEW.execution_mode,
        NEW.simulation,
        NEW.scenario_id
    ) THEN
        RAISE EXCEPTION 'Journey execution context is immutable'
            USING ERRCODE = '23514';
    END IF;

    IF NEW.simulation IS DISTINCT FROM (NEW.scenario_id IS NOT NULL) THEN
        RAISE EXCEPTION 'Journey simulation and scenario must be set together'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.simulation AND NEW.execution_mode NOT IN ('DRY_RUN', 'SANDBOX') THEN
        RAISE EXCEPTION 'Journey simulation is not allowed in this execution mode'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.scenario_id IS NOT NULL THEN
        PERFORM 1
          FROM public.portfolio_simulationscenario AS scenario
         WHERE scenario.id = NEW.scenario_id
           AND scenario.organization_id = NEW.organization_id
           AND scenario.execution_mode = NEW.execution_mode;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Journey scenario scope mismatch'
                USING ERRCODE = '23503';
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_journey_child_scope()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND OLD.journey_id IS DISTINCT FROM NEW.journey_id THEN
        RAISE EXCEPTION 'Journey child ownership is immutable'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.journey_id IS NULL THEN
        RETURN NEW;
    END IF;

    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
     WHERE journey.id = NEW.journey_id
       AND journey.organization_id = NEW.organization_id
       AND journey.execution_mode = NEW.execution_mode
       AND journey.simulation = NEW.simulation
       AND journey.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Journey child scope mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_prospect_journey_lineage()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.experiments_autopilotcampaign AS campaign
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.id = campaign.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.company_growth_team_id = campaign.team_id
       AND mandate.execution_mode = NEW.execution_mode
       AND mandate.version = NEW.mandate_version
       AND campaign.mandate_version = NEW.mandate_version
      JOIN public.portfolio_productmarkethypothesis AS hypothesis
        ON hypothesis.id = NEW.hypothesis_id
       AND hypothesis.id = campaign.hypothesis_id
       AND hypothesis.organization_id = NEW.organization_id
       AND hypothesis.team_id = campaign.team_id
       AND hypothesis.mandate_id = NEW.mandate_id
       AND hypothesis.mandate_version = NEW.mandate_version
       AND hypothesis.product_snapshot_id = NEW.product_snapshot_id
       AND hypothesis.execution_mode = NEW.execution_mode
       AND hypothesis.simulation = NEW.simulation
       AND hypothesis.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_productsnapshot AS product
        ON product.id = NEW.product_snapshot_id
       AND product.id = campaign.product_snapshot_id
       AND product.organization_id = NEW.organization_id
       AND product.execution_mode = NEW.execution_mode
       AND product.simulation = NEW.simulation
       AND product.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.team_runtime_teamruntimebinding AS binding
        ON binding.id = NEW.runtime_binding_id
       AND binding.id = campaign.runtime_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.team_id = campaign.team_id
       AND binding.mandate_id = NEW.mandate_id
       AND binding.mandate_version = NEW.mandate_version
       AND binding.execution_mode = NEW.execution_mode
       AND binding.simulation = NEW.simulation
       AND binding.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND binding.activation_epoch = NEW.activation_epoch
       AND binding.generation = NEW.binding_generation
     WHERE campaign.id = NEW.campaign_id
       AND campaign.organization_id = NEW.organization_id
       AND campaign.execution_mode = NEW.execution_mode
       AND campaign.simulation = NEW.simulation
       AND campaign.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND campaign.activation_epoch = NEW.activation_epoch
       AND campaign.binding_generation = NEW.binding_generation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ProspectJourney scope or lineage mismatch'
            USING ERRCODE = '23503';
    END IF;

    IF NEW.personalized_page_version_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
          FROM public.journeys_personalizedpageversion AS page
         WHERE page.id = NEW.personalized_page_version_id
           AND page.journey_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'ProspectJourney latest page mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.latest_policy_decision_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
          FROM public.journeys_policydecisionrecord AS decision
         WHERE decision.id = NEW.latest_policy_decision_id
           AND decision.journey_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'ProspectJourney latest policy decision mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.latest_delivery_attempt_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
          FROM public.journeys_deliveryattempt AS attempt
         WHERE attempt.id = NEW.latest_delivery_attempt_id
           AND attempt.journey_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'ProspectJourney latest delivery attempt mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.latest_engagement_event_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
          FROM public.journeys_engagementevent AS event
         WHERE event.id = NEW.latest_engagement_event_id
           AND event.journey_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'ProspectJourney latest engagement event mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.followup_schedule_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
          FROM public.journeys_followupschedule AS followup
         WHERE followup.id = NEW.followup_schedule_id
           AND followup.journey_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'ProspectJourney current followup mismatch'
            USING ERRCODE = '23503';
    END IF;
    IF NEW.handoff_id IS NOT NULL AND NOT EXISTS (
        SELECT 1
          FROM public.journeys_handoff AS handoff
         WHERE handoff.id = NEW.handoff_id
           AND handoff.journey_id = NEW.id
    ) THEN
        RAISE EXCEPTION 'ProspectJourney current handoff mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_journey_page_lineage()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
      JOIN public.experiments_autopilotcampaign AS campaign
        ON campaign.id = NEW.campaign_id
       AND campaign.id = journey.campaign_id
       AND campaign.organization_id = NEW.organization_id
       AND campaign.execution_mode = NEW.execution_mode
       AND campaign.simulation = NEW.simulation
       AND campaign.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_productsnapshot AS product
        ON product.id = NEW.product_snapshot_id
       AND product.id = journey.product_snapshot_id
       AND product.organization_id = NEW.organization_id
       AND product.execution_mode = NEW.execution_mode
       AND product.simulation = NEW.simulation
       AND product.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
     WHERE journey.id = NEW.journey_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'PersonalizedPageVersion Journey lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_journey_message_lineage()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.journeys_personalizedpageversion AS page
     WHERE page.id = NEW.page_version_id
       AND page.journey_id = NEW.journey_id
       AND page.organization_id = NEW.organization_id
       AND page.execution_mode = NEW.execution_mode
       AND page.simulation = NEW.simulation
       AND page.scenario_id IS NOT DISTINCT FROM NEW.scenario_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'MessageVersion page Journey mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_journey_delivery_lineage()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
      JOIN public.journeys_channelendpoint AS endpoint
        ON endpoint.id = NEW.channel_endpoint_id
       AND endpoint.journey_id = journey.id
       AND endpoint.organization_id = NEW.organization_id
       AND endpoint.execution_mode = NEW.execution_mode
       AND endpoint.simulation = NEW.simulation
       AND endpoint.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.journeys_messageversion AS message
        ON message.id = NEW.message_version_id
       AND message.journey_id = journey.id
       AND message.organization_id = NEW.organization_id
       AND message.execution_mode = NEW.execution_mode
       AND message.simulation = NEW.simulation
       AND message.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.journeys_policydecisionrecord AS decision
        ON decision.id = NEW.policy_decision_id
       AND decision.journey_id = journey.id
       AND decision.organization_id = NEW.organization_id
       AND decision.execution_mode = NEW.execution_mode
       AND decision.simulation = NEW.simulation
       AND decision.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.team_runtime_teamruntimebinding AS binding
        ON binding.id = NEW.runtime_binding_id
       AND binding.id = journey.runtime_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.execution_mode = NEW.execution_mode
       AND binding.simulation = NEW.simulation
       AND binding.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND binding.activation_epoch = NEW.activation_epoch
       AND binding.generation = NEW.binding_generation
     WHERE journey.id = NEW.journey_id
       AND journey.activation_epoch = NEW.activation_epoch
       AND journey.binding_generation = NEW.binding_generation;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'DeliveryAttempt Journey lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_journey_budget_lineage()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.id = journey.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.execution_mode = NEW.execution_mode
      JOIN public.experiments_autopilotcampaign AS campaign
        ON campaign.id = NEW.campaign_id
       AND campaign.id = journey.campaign_id
       AND campaign.mandate_id = NEW.mandate_id
       AND campaign.organization_id = NEW.organization_id
       AND campaign.execution_mode = NEW.execution_mode
       AND campaign.simulation = NEW.simulation
       AND campaign.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
     WHERE journey.id = NEW.journey_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'BudgetReservation Journey lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_journey_frequency_lineage()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
      JOIN public.experiments_autopilotcampaign AS campaign
        ON campaign.id = NEW.campaign_id
       AND campaign.id = journey.campaign_id
       AND campaign.organization_id = NEW.organization_id
       AND campaign.execution_mode = NEW.execution_mode
       AND campaign.simulation = NEW.simulation
       AND campaign.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
     WHERE journey.id = NEW.journey_id
       AND journey.normalized_account_key = NEW.normalized_account_key;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'FrequencyReservation Journey lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_journey_handoff_subject()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF NEW.subject_type = 'PROSPECT_JOURNEY' AND (
        NEW.journey_id IS NULL OR NEW.subject_id IS DISTINCT FROM NEW.journey_id
    ) THEN
        RAISE EXCEPTION 'Handoff Journey subject mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;
"""


DROP_FUNCTION_SQL = r"""
DROP FUNCTION IF EXISTS public.growth_enforce_journey_handoff_subject();
DROP FUNCTION IF EXISTS public.growth_enforce_journey_frequency_lineage();
DROP FUNCTION IF EXISTS public.growth_enforce_journey_budget_lineage();
DROP FUNCTION IF EXISTS public.growth_enforce_journey_delivery_lineage();
DROP FUNCTION IF EXISTS public.growth_enforce_journey_message_lineage();
DROP FUNCTION IF EXISTS public.growth_enforce_journey_page_lineage();
DROP FUNCTION IF EXISTS public.growth_enforce_prospect_journey_lineage();
DROP FUNCTION IF EXISTS public.growth_enforce_journey_child_scope();
DROP FUNCTION IF EXISTS public.growth_enforce_journey_scenario_scope();
"""


def _replace_trigger(cursor, quote, *, table: str, trigger: str, function: str) -> None:
    table_sql = quote(table)
    trigger_sql = quote(trigger)
    cursor.execute(f"DROP TRIGGER IF EXISTS {trigger_sql} ON {table_sql}")
    cursor.execute(
        f"CREATE TRIGGER {trigger_sql} BEFORE INSERT OR UPDATE ON {table_sql} "
        f"FOR EACH ROW EXECUTE FUNCTION public.{function}()"
    )


def install_scope_triggers(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(SCOPE_FUNCTION_SQL)
        for table in SCENARIO_SCOPE_TABLES:
            _replace_trigger(
                cursor,
                quote,
                table=table,
                trigger="growth_journey_00_scenario_scope",
                function="growth_enforce_journey_scenario_scope",
            )
        for table in JOURNEY_SCOPE_TABLES:
            _replace_trigger(
                cursor,
                quote,
                table=table,
                trigger="growth_journey_10_child_scope",
                function="growth_enforce_journey_child_scope",
            )
        for table, trigger, function in SPECIALIZED_SCOPE_TRIGGERS:
            _replace_trigger(
                cursor,
                quote,
                table=table,
                trigger=trigger,
                function=function,
            )


def remove_scope_triggers(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        for table, trigger, _function in reversed(SPECIALIZED_SCOPE_TRIGGERS):
            cursor.execute(f"DROP TRIGGER IF EXISTS {quote(trigger)} ON {quote(table)}")
        for table in reversed(JOURNEY_SCOPE_TABLES):
            cursor.execute(
                f"DROP TRIGGER IF EXISTS {quote('growth_journey_10_child_scope')} ON {quote(table)}"
            )
        for table in reversed(SCENARIO_SCOPE_TABLES):
            cursor.execute(
                "DROP TRIGGER IF EXISTS "
                f"{quote('growth_journey_00_scenario_scope')} ON {quote(table)}"
            )
        cursor.execute(DROP_FUNCTION_SQL)


class Migration(migrations.Migration):
    dependencies = [("journeys", "0002_mode_rls_least_privilege")]

    operations = [migrations.RunPython(install_scope_triggers, remove_scope_triggers)]

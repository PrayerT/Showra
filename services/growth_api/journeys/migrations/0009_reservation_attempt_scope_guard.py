from django.db import migrations

FORWARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_journey_budget_lineage()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    PERFORM 1
      FROM public.journeys_prospectjourney AS journey
      JOIN public.journeys_deliveryattempt AS attempt
        ON attempt.id = NEW.delivery_attempt_id
       AND attempt.journey_id = journey.id
       AND attempt.logical_operation_id = NEW.logical_operation_id
       AND attempt.organization_id = NEW.organization_id
       AND attempt.execution_mode = NEW.execution_mode
       AND attempt.simulation = NEW.simulation
       AND attempt.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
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
        RAISE EXCEPTION 'BudgetReservation DeliveryAttempt lineage mismatch'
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
      JOIN public.journeys_deliveryattempt AS attempt
        ON attempt.id = NEW.delivery_attempt_id
       AND attempt.journey_id = journey.id
       AND attempt.logical_operation_id = NEW.logical_operation_id
       AND attempt.organization_id = NEW.organization_id
       AND attempt.execution_mode = NEW.execution_mode
       AND attempt.simulation = NEW.simulation
       AND attempt.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.journeys_messageversion AS message
        ON message.id = attempt.message_version_id
       AND message.journey_id = journey.id
       AND (
            (NEW.contact_kind = 'INITIAL' AND message.message_type = 'INITIAL_OUTREACH')
            OR (NEW.contact_kind = 'FOLLOWUP' AND message.message_type LIKE 'FOLLOWUP%')
       )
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
        RAISE EXCEPTION 'FrequencyReservation DeliveryAttempt lineage mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;
"""


REVERSE_SQL = r"""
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
"""


def install_reservation_scope_guard(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)


def restore_reservation_scope_guard(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [("journeys", "0008_frequency_initial_contact_claim")]

    operations = [
        migrations.RunPython(
            install_reservation_scope_guard,
            restore_reservation_scope_guard,
        )
    ]

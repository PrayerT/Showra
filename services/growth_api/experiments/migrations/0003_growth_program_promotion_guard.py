from django.db import migrations

STRENGTHEN_GROWTH_PROGRAM_SCOPE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_growth_program_scope()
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
        OLD.scenario_id,
        OLD.correlation_id
    ) IS DISTINCT FROM ROW(
        NEW.organization_id,
        NEW.execution_mode,
        NEW.simulation,
        NEW.scenario_id,
        NEW.correlation_id
    ) THEN
        RAISE EXCEPTION 'GrowthProgram execution context is immutable'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1
      FROM public.teams_companygrowthteam AS team
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.company_growth_team_id = team.id
       AND mandate.execution_mode = NEW.execution_mode
       AND mandate.version = NEW.mandate_version
      JOIN public.experiments_marketexperiment AS source
        ON source.id = NEW.source_experiment_id
       AND source.organization_id = NEW.organization_id
       AND source.team_id = team.id
       AND source.mandate_id = mandate.id
       AND source.mandate_version = NEW.mandate_version
       AND source.hypothesis_id = NEW.hypothesis_id
       AND source.product_snapshot_id = NEW.product_snapshot_id
       AND source.runtime_binding_id = NEW.runtime_binding_id
       AND source.activation_epoch = NEW.activation_epoch
       AND source.binding_generation = NEW.binding_generation
       AND source.execution_mode = NEW.execution_mode
       AND source.simulation = NEW.simulation
       AND source.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND source.correlation_id = NEW.correlation_id
       AND source.status = 'PROMOTED'
      JOIN public.portfolio_productmarkethypothesis AS hypothesis
        ON hypothesis.id = NEW.hypothesis_id
       AND hypothesis.organization_id = NEW.organization_id
       AND hypothesis.team_id = team.id
       AND hypothesis.mandate_id = mandate.id
       AND hypothesis.mandate_version = NEW.mandate_version
       AND hypothesis.product_snapshot_id = NEW.product_snapshot_id
       AND hypothesis.execution_mode = NEW.execution_mode
       AND hypothesis.simulation = NEW.simulation
       AND hypothesis.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND hypothesis.correlation_id = NEW.correlation_id
       AND hypothesis.status = 'VALIDATED'
      JOIN public.experiments_graduationdecision AS graduation
        ON graduation.experiment_id = source.id
       AND graduation.organization_id = NEW.organization_id
       AND graduation.mandate_id = mandate.id
       AND graduation.mandate_version = NEW.mandate_version
       AND graduation.hypothesis_id = NEW.hypothesis_id
       AND graduation.execution_mode = NEW.execution_mode
       AND graduation.simulation = NEW.simulation
       AND graduation.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND graduation.correlation_id = NEW.correlation_id
       AND graduation.decision = 'PROMOTE'
      JOIN public.portfolio_productsnapshot AS product
        ON product.id = NEW.product_snapshot_id
       AND product.organization_id = NEW.organization_id
       AND product.execution_mode = NEW.execution_mode
       AND product.simulation = NEW.simulation
       AND product.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.team_runtime_teamruntimebinding AS binding
        ON binding.id = NEW.runtime_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.team_id = team.id
       AND binding.mandate_id = mandate.id
       AND binding.mandate_version = NEW.mandate_version
       AND binding.execution_mode = NEW.execution_mode
       AND binding.simulation = NEW.simulation
       AND binding.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND binding.correlation_id = NEW.correlation_id
       AND binding.activation_epoch = NEW.activation_epoch
       AND binding.generation = NEW.binding_generation
     WHERE team.id = NEW.team_id
       AND team.organization_id = NEW.organization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'GrowthProgram promotion proof mismatch'
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;
"""


RESTORE_INITIAL_GROWTH_PROGRAM_SCOPE_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_growth_program_scope()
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
        OLD.scenario_id,
        OLD.correlation_id
    ) IS DISTINCT FROM ROW(
        NEW.organization_id,
        NEW.execution_mode,
        NEW.simulation,
        NEW.scenario_id,
        NEW.correlation_id
    ) THEN
        RAISE EXCEPTION 'GrowthProgram execution context is immutable'
            USING ERRCODE = '23514';
    END IF;

    PERFORM 1
      FROM public.teams_companygrowthteam AS team
      JOIN public.teams_growthmandate AS mandate
        ON mandate.id = NEW.mandate_id
       AND mandate.organization_id = NEW.organization_id
       AND mandate.company_growth_team_id = team.id
       AND mandate.execution_mode = NEW.execution_mode
       AND mandate.version = NEW.mandate_version
      JOIN public.experiments_marketexperiment AS source
        ON source.id = NEW.source_experiment_id
       AND source.organization_id = NEW.organization_id
       AND source.team_id = team.id
       AND source.mandate_id = mandate.id
       AND source.mandate_version = NEW.mandate_version
       AND source.hypothesis_id = NEW.hypothesis_id
       AND source.product_snapshot_id = NEW.product_snapshot_id
       AND source.execution_mode = NEW.execution_mode
       AND source.simulation = NEW.simulation
       AND source.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_productmarkethypothesis AS hypothesis
        ON hypothesis.id = NEW.hypothesis_id
       AND hypothesis.organization_id = NEW.organization_id
       AND hypothesis.team_id = team.id
       AND hypothesis.mandate_id = mandate.id
       AND hypothesis.mandate_version = NEW.mandate_version
       AND hypothesis.product_snapshot_id = NEW.product_snapshot_id
       AND hypothesis.execution_mode = NEW.execution_mode
       AND hypothesis.simulation = NEW.simulation
       AND hypothesis.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.portfolio_productsnapshot AS product
        ON product.id = NEW.product_snapshot_id
       AND product.organization_id = NEW.organization_id
       AND product.execution_mode = NEW.execution_mode
       AND product.simulation = NEW.simulation
       AND product.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
      JOIN public.team_runtime_teamruntimebinding AS binding
        ON binding.id = NEW.runtime_binding_id
       AND binding.organization_id = NEW.organization_id
       AND binding.team_id = team.id
       AND binding.mandate_id = mandate.id
       AND binding.mandate_version = NEW.mandate_version
       AND binding.execution_mode = NEW.execution_mode
       AND binding.simulation = NEW.simulation
       AND binding.scenario_id IS NOT DISTINCT FROM NEW.scenario_id
       AND binding.correlation_id = NEW.correlation_id
       AND binding.activation_epoch = NEW.activation_epoch
       AND binding.generation = NEW.binding_generation
     WHERE team.id = NEW.team_id
       AND team.organization_id = NEW.organization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'GrowthProgram scope mismatch' USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END;
$$;
"""


def strengthen_growth_program_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(STRENGTHEN_GROWTH_PROGRAM_SCOPE_SQL)


def restore_initial_growth_program_scope(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(RESTORE_INITIAL_GROWTH_PROGRAM_SCOPE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("experiments", "0002_graduationdecision"),
    ]

    operations = [
        migrations.RunPython(
            strengthen_growth_program_scope,
            restore_initial_growth_program_scope,
        ),
    ]

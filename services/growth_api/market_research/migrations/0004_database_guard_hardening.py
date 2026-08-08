from __future__ import annotations

from django.db import migrations

TABLES = (
    "market_research_searchproviderbinding",
    "market_research_searchrun",
    "market_research_searchpagereceipt",
    "market_research_searchcandidateobservation",
    "market_research_sourceevidencesnapshot",
    "market_research_legalentityidentity",
    "market_research_legalentityalias",
    "market_research_buyersignalobservation",
    "market_research_shadowqualificationdecision",
    "market_research_qualificationevidencelink",
)


GUARD_SQL = r"""
CREATE OR REPLACE FUNCTION public.growth_enforce_market_research_binding_admission()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF jsonb_typeof(NEW.source_policy_document) IS DISTINCT FROM 'object'
       OR NEW.source_policy_document ->> 'source_id' IS DISTINCT FROM NEW.source_id
       OR NEW.source_policy_document ->> 'policy_version'
          IS DISTINCT FROM NEW.source_policy_version
       OR NEW.source_policy_document -> 'official_or_authorized_interface'
          IS DISTINCT FROM 'true'::jsonb
       OR NEW.source_policy_document -> 'requires_login' IS DISTINCT FROM 'false'::jsonb
       OR NEW.source_policy_document -> 'requires_captcha' IS DISTINCT FROM 'false'::jsonb
       OR NEW.source_policy_document -> 'returns_personal_data'
          IS DISTINCT FROM 'false'::jsonb
       OR NEW.source_policy_document ->> 'authorization_basis'
          IS DISTINCT FROM NEW.authorization_basis
       OR NEW.source_policy_document ->> 'access_method'
          IS DISTINCT FROM NEW.access_method
       OR NEW.customer_side_effects
       OR NEW.customer_write_operations
       OR (NEW.expires_at IS NOT NULL AND NEW.expires_at <= NEW.admitted_at)
       OR (NEW.source_policy_expires_at IS NOT NULL
           AND NEW.source_policy_expires_at <= NEW.admitted_at) THEN
        RAISE EXCEPTION 'SearchProviderBinding admission policy is unsafe or inconsistent'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_reject_market_research_delete()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    RAISE EXCEPTION 'LIVE Shadow ledger records cannot be deleted'
        USING ERRCODE = '23514';
END;
$$;
"""


def install_database_guard_hardening(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(GUARD_SQL)
        binding_table = quote("market_research_searchproviderbinding")
        cursor.execute(
            f"DROP TRIGGER IF EXISTS {quote('growth_market_research_binding_admission')} "
            f"ON {binding_table}"
        )
        cursor.execute(
            f"CREATE TRIGGER {quote('growth_market_research_binding_admission')} "
            f"BEFORE INSERT OR UPDATE ON {binding_table} FOR EACH ROW "
            "EXECUTE FUNCTION public.growth_enforce_market_research_binding_admission()"
        )
        for table in TABLES:
            table_sql = quote(table)
            cursor.execute(
                f"DROP TRIGGER IF EXISTS {quote('growth_market_research_reject_delete')} "
                f"ON {table_sql}"
            )
            cursor.execute(
                f"CREATE TRIGGER {quote('growth_market_research_reject_delete')} "
                f"BEFORE DELETE ON {table_sql} FOR EACH ROW "
                "EXECUTE FUNCTION public.growth_reject_market_research_delete()"
            )


def remove_database_guard_hardening(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.quote_name
    with schema_editor.connection.cursor() as cursor:
        for table in TABLES:
            cursor.execute(
                f"DROP TRIGGER IF EXISTS {quote('growth_market_research_reject_delete')} "
                f"ON {quote(table)}"
            )
        cursor.execute(
            f"DROP TRIGGER IF EXISTS {quote('growth_market_research_binding_admission')} "
            f"ON {quote('market_research_searchproviderbinding')}"
        )
        cursor.execute("DROP FUNCTION IF EXISTS public.growth_reject_market_research_delete()")
        cursor.execute(
            "DROP FUNCTION IF EXISTS public.growth_enforce_market_research_binding_admission()"
        )


class Migration(migrations.Migration):
    dependencies = [
        (
            "market_research",
            "0003_remove_buyersignalobservation_market_research_buyer_signal_expiry_valid_and_more",
        )
    ]

    operations = [
        migrations.RunPython(
            install_database_guard_hardening,
            remove_database_guard_hardening,
        )
    ]

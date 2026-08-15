# ruff: noqa: E501 — SECURITY DEFINER function kept verbatim for exact ledger semantics.
"""Expose the active LIVE search-only Provider admission via a SECURITY DEFINER reader.

The market_research search-provider admission/binding rows live behind a
capability-scoped RLS policy (``growth_live_shadow_ledger_select``) that filters
rows unless the LIVE worker has an active tenant-capability lease.  The TeamRun
Search stage only needs to *read* the frozen admission/binding to build its
exact-search authority, so expose a read-only helper owned by the table owner
(row_security=off, search_path pinned) and grant EXECUTE to the LIVE role.
"""

from __future__ import annotations

from django.db import migrations

_UP = """
CREATE OR REPLACE FUNCTION public.growth_live_active_search_provider_admission_v1(
    p_org uuid,
    p_checked_at timestamp with time zone
) RETURNS jsonb
LANGUAGE sql
STABLE
SECURITY DEFINER
SET row_security = off
SET search_path = public
AS $func$
    SELECT COALESCE(
        jsonb_agg(
            jsonb_build_object(
                'admission', to_jsonb(a),
                'provider_binding', to_jsonb(b)
            )
            ORDER BY a.id
        ),
        '[]'::jsonb
    )
    FROM public.market_research_searchprovideradmission AS a
    JOIN public.market_research_searchproviderbinding AS b
      ON b.id = a.provider_binding_id
    WHERE a.organization_id = p_org
      AND a.execution_mode = 'LIVE'
      AND a.simulation = false
      AND a.operation_scope = 'SEARCH_ONLY'
      AND a.max_source_fetches = 0
      AND a.issued_at <= p_checked_at
      AND a.expires_at > p_checked_at
      AND a.customer_side_effects = false
      AND a.customer_write_operations = false
      AND b.execution_mode = 'LIVE'
      AND b.simulation = false
      AND b.admitted_at <= p_checked_at
      AND b.customer_side_effects = false
      AND b.customer_write_operations = false
      AND b.persisted_personal_data = false
      AND (b.expires_at IS NULL OR b.expires_at > p_checked_at)
      AND (b.source_policy_expires_at IS NULL OR b.source_policy_expires_at > p_checked_at)
$func$;

GRANT EXECUTE ON FUNCTION public.growth_live_active_search_provider_admission_v1(uuid, timestamp with time zone)
    TO showra_growth_live;
REVOKE EXECUTE ON FUNCTION public.growth_live_active_search_provider_admission_v1(uuid, timestamp with time zone)
    FROM PUBLIC;
"""

_DOWN = """
DROP FUNCTION IF EXISTS public.growth_live_active_search_provider_admission_v1(uuid, timestamp with time zone);
"""


def apply_search_provider_admission_function(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_UP)


def reverse_search_provider_admission_function(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(_DOWN)


class Migration(migrations.Migration):
    dependencies = [
        ("market_research", "0041_v3_query_plan_research_scope"),
    ]

    operations = [
        migrations.RunPython(
            apply_search_provider_admission_function,
            reverse_code=reverse_search_provider_admission_function,
        ),
    ]

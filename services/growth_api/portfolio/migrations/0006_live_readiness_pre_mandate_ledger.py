import uuid

import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

READINESS_TABLES = (
    "portfolio_livereadinessrun",
    "portfolio_liveportfoliosnapshot",
    "portfolio_liveportfoliosnapshotitem",
    "portfolio_liveproductsnapshot",
    "portfolio_liveproductpromotiongateresult",
    "portfolio_liveproductpromotionassessment",
)

BLOCKED_WORKER_ROLES = (
    "showra_growth_live",
    "showra_growth_dry_run",
    "showra_growth_sandbox",
    "showra_growth_live_shadow_ledger",
    "showra_growth_live_shadow_network",
)

TENANT_POLICY = "growth_live_readiness_control_plane"

INSTALL_TRIGGER_SQL = r"""
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_canonical_jsonb(value jsonb)
RETURNS text
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    result text;
BEGIN
    CASE jsonb_typeof(value)
      WHEN 'object' THEN
        SELECT '{' || COALESCE(
            string_agg(
                to_jsonb(item.key)::text || ':' ||
                public.growth_live_readiness_canonical_jsonb(item.value),
                ',' ORDER BY item.key
            ),
            ''
        ) || '}' INTO result
          FROM jsonb_each(value) AS item;
      WHEN 'array' THEN
        SELECT '[' || COALESCE(
            string_agg(
                public.growth_live_readiness_canonical_jsonb(item.value),
                ',' ORDER BY item.ordinality
            ),
            ''
        ) || ']' INTO result
          FROM jsonb_array_elements(value)
               WITH ORDINALITY AS item(value, ordinality);
      ELSE
        result := value::text;
    END CASE;
    RETURN result;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_canonical_sha256(value jsonb)
RETURNS text
LANGUAGE sql
IMMUTABLE
STRICT
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
    SELECT 'sha256:' || encode(
        digest(
            convert_to(
                public.growth_live_readiness_canonical_jsonb(value),
                'UTF8'
            ),
            'sha256'
        ),
        'hex'
    )
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_text_sha256(value text)
RETURNS text
LANGUAGE sql
IMMUTABLE
STRICT
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
    SELECT 'sha256:' || encode(
        digest(convert_to(value, 'UTF8'), 'sha256'),
        'hex'
    )
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_nonempty_plain_text(value text)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
    -- Match Python str.strip()/str.isspace() explicitly.  PostgreSQL btrim's
    -- default only removes ASCII space and POSIX character classes are
    -- locale-sensitive.
    SELECT value IS NOT NULL
       AND btrim(
            value,
            ' '
            || chr(9) || chr(10) || chr(11) || chr(12) || chr(13)
            || chr(28) || chr(29) || chr(30) || chr(31)
            || chr(133) || chr(160) || chr(5760)
            || chr(8192) || chr(8193) || chr(8194) || chr(8195)
            || chr(8196) || chr(8197) || chr(8198) || chr(8199)
            || chr(8200) || chr(8201) || chr(8202)
            || chr(8232) || chr(8233) || chr(8239)
            || chr(8287) || chr(12288)
       ) <> ''
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_parse_timestamptz(value text)
RETURNS timestamptz
LANGUAGE plpgsql
STABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF value IS NULL
       OR NOT public.growth_live_readiness_nonempty_plain_text(value)
       OR value !~
          '^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):'
          '[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?'
          '(Z|[+-]((0[0-9]|1[0-3]):[0-5][0-9]|14:00))$' THEN
        RETURN NULL;
    END IF;
    RETURN value::timestamptz;
EXCEPTION WHEN OTHERS THEN
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_nonnegative_number(value jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF jsonb_typeof(value) IS DISTINCT FROM 'number' THEN
        RETURN false;
    END IF;
    RETURN (value #>> '{}')::numeric >= 0;
EXCEPTION WHEN OTHERS THEN
    RETURN false;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_positive_number(value jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF jsonb_typeof(value) IS DISTINCT FROM 'number' THEN
        RETURN false;
    END IF;
    RETURN (value #>> '{}')::numeric > 0;
EXCEPTION WHEN OTHERS THEN
    RETURN false;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_nonempty_text(value jsonb)
RETURNS boolean
LANGUAGE sql
IMMUTABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
    SELECT jsonb_typeof(value) IS NOT DISTINCT FROM 'string'
       AND public.growth_live_readiness_nonempty_plain_text(value #>> '{}')
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_nonempty_text_array(value jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF jsonb_typeof(value) IS DISTINCT FROM 'array'
       OR jsonb_array_length(value) = 0 THEN
        RETURN false;
    END IF;
    RETURN NOT EXISTS (
        SELECT 1 FROM jsonb_array_elements(value) AS item
         WHERE NOT public.growth_live_readiness_nonempty_text(item)
    );
EXCEPTION WHEN OTHERS THEN
    RETURN false;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_nonempty_object(value jsonb)
RETURNS boolean
LANGUAGE plpgsql
IMMUTABLE
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    IF jsonb_typeof(value) IS DISTINCT FROM 'object' THEN
        RETURN false;
    END IF;
    RETURN EXISTS (SELECT 1 FROM jsonb_object_keys(value) LIMIT 1);
EXCEPTION WHEN OTHERS THEN
    RETURN false;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_expected_index_failures(
    frozen_index jsonb
)
RETURNS jsonb
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    gates jsonb := '[]'::jsonb;
    publication text;
    capacity text;
BEGIN
    IF jsonb_typeof(frozen_index) IS DISTINCT FROM 'object'
       OR jsonb_typeof(frozen_index->'claim_summary') IS DISTINCT FROM 'object'
       OR jsonb_typeof(frozen_index->'asset_summary') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'invalid frozen Catalog index document';
    END IF;
    publication := frozen_index->>'status';
    capacity := frozen_index->>'capacity_status';
    IF publication IS DISTINCT FROM 'PUBLISHED' THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'PUBLICATION',
            'outcome', 'FAIL',
            'reason_codes', jsonb_build_array(
                CASE WHEN publication = 'ARCHIVED'
                     THEN 'PRODUCT_ARCHIVED'
                     ELSE 'PRODUCT_NOT_PUBLISHED' END
            )
        ));
    END IF;
    IF NOT public.growth_live_readiness_positive_number(
        frozen_index->'claim_summary'->'approved_count'
    ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'APPROVED_CLAIMS',
            'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('NO_APPROVED_CLAIMS')
        ));
    END IF;
    IF capacity = 'UNAVAILABLE' THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'CAPACITY',
            'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('CAPACITY_UNAVAILABLE')
        ));
    END IF;
    IF frozen_index->'asset_summary'->'page_payload_ready'
          IS DISTINCT FROM 'true'::jsonb
       OR NOT public.growth_live_readiness_positive_number(
              frozen_index->'asset_summary'->'public_qa_passed_image_count'
          ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'PAGE_MEDIA',
            'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('NO_PAGE_READY_MEDIA')
        ));
    END IF;
    RETURN gates;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_live_readiness_expected_full_gates(
    document jsonb,
    allowed_regions jsonb,
    evaluated_at timestamptz
)
RETURNS jsonb
LANGUAGE plpgsql
STABLE
STRICT
PARALLEL SAFE
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    gates jsonb := '[]'::jsonb;
    reasons jsonb;
    evidence_ids text[];
    commercial jsonb;
    certification jsonb;
    capacity jsonb;
    assets jsonb;
    capabilities jsonb;
    declared_regions jsonb;
    regions_known boolean;
    outbound_allowed jsonb;
    scopes_explicit boolean;
    source_ref text;
    as_of timestamptz;
    valid_until timestamptz;
    snapshot_time timestamptz;
BEGIN
    IF jsonb_typeof(document) IS DISTINCT FROM 'object'
       OR jsonb_typeof(allowed_regions) IS DISTINCT FROM 'array'
       OR jsonb_typeof(document->'facts') IS DISTINCT FROM 'array'
       OR jsonb_typeof(document->'approved_claims') IS DISTINCT FROM 'array'
       OR jsonb_typeof(document->'applications') IS DISTINCT FROM 'array'
       OR jsonb_typeof(document->'technical_constraints') IS DISTINCT FROM 'array'
       OR jsonb_typeof(document->'evidence_refs') IS DISTINCT FROM 'array'
       OR jsonb_typeof(document->'commercial_constraints') IS DISTINCT FROM 'object'
       OR jsonb_typeof(document->'certification_snapshot') IS DISTINCT FROM 'object'
       OR jsonb_typeof(document->'capacity_snapshot') IS DISTINCT FROM 'object'
       OR jsonb_typeof(document->'asset_summary') IS DISTINCT FROM 'object'
       OR jsonb_typeof(document->'cta_capabilities') IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'invalid frozen Catalog ProductSnapshot payload';
    END IF;

    SELECT COALESCE(array_agg(ref->>'evidence_id'), ARRAY[]::text[])
      INTO evidence_ids
      FROM jsonb_array_elements(document->'evidence_refs') AS ref;

    IF document->>'publication_status' = 'PUBLISHED' THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'PUBLICATION', 'outcome', 'PASS',
            'reason_codes', '[]'::jsonb
        ));
    ELSE
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'PUBLICATION', 'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('PRODUCT_NOT_PUBLISHED')
        ));
    END IF;

    gates := gates || jsonb_build_array(jsonb_build_object(
        'gate_code', 'MANDATE_SCOPE', 'outcome', 'PASS',
        'reason_codes', '[]'::jsonb
    ));

    IF jsonb_array_length(document->'approved_claims') = 0 THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'APPROVED_CLAIMS', 'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('NO_APPROVED_CLAIMS')
        ));
    ELSIF EXISTS (
        SELECT 1
          FROM jsonb_array_elements(document->'approved_claims') AS claim
          CROSS JOIN LATERAL jsonb_array_elements_text(claim->'evidence_ids') AS evidence_id
         WHERE NOT evidence_id = ANY(evidence_ids)
    ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'APPROVED_CLAIMS', 'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('CLAIM_EVIDENCE_UNRESOLVED')
        ));
    ELSE
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'APPROVED_CLAIMS', 'outcome', 'PASS',
            'reason_codes', '[]'::jsonb
        ));
    END IF;

    IF EXISTS (
        SELECT 1
          FROM jsonb_array_elements(
                   document->'facts' || document->'applications' ||
                   document->'technical_constraints'
               ) AS fact
          CROSS JOIN LATERAL jsonb_array_elements_text(fact->'evidence_ids') AS evidence_id
         WHERE NOT evidence_id = ANY(evidence_ids)
    ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'EVIDENCE_TRACEABILITY', 'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('EVIDENCE_REF_UNRESOLVED')
        ));
    ELSE
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'EVIDENCE_TRACEABILITY', 'outcome', 'PASS',
            'reason_codes', '[]'::jsonb
        ));
    END IF;

    IF jsonb_array_length(document->'applications') = 0 THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'APPLICATIONS', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('APPLICATIONS_UNSPECIFIED')
        ));
    ELSIF EXISTS (
        SELECT 1 FROM jsonb_array_elements(document->'applications') AS fact
         WHERE fact->>'epistemic_type' IN ('HYPOTHESIS', 'UNKNOWN')
    ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'APPLICATIONS', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('APPLICATION_UNKNOWN')
        ));
    ELSE
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'APPLICATIONS', 'outcome', 'PASS',
            'reason_codes', '[]'::jsonb
        ));
    END IF;

    IF jsonb_array_length(document->'technical_constraints') = 0 THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'TECHNICAL_CONSTRAINTS', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('TECHNICAL_CONSTRAINTS_UNSPECIFIED')
        ));
    ELSIF EXISTS (
        SELECT 1 FROM jsonb_array_elements(document->'technical_constraints') AS fact
         WHERE fact->>'epistemic_type' IN ('HYPOTHESIS', 'UNKNOWN')
    ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'TECHNICAL_CONSTRAINTS', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('CRITICAL_TECHNICAL_CONSTRAINT_UNKNOWN')
        ));
    ELSE
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'TECHNICAL_CONSTRAINTS', 'outcome', 'PASS',
            'reason_codes', '[]'::jsonb
        ));
    END IF;

    commercial := document->'commercial_constraints';
    IF commercial->'constraints_known' IS DISTINCT FROM 'true'::jsonb THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'COMMERCIAL_CONSTRAINTS', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('COMMERCIAL_CONSTRAINTS_UNKNOWN')
        ));
    ELSE
        reasons := '[]'::jsonb;
        declared_regions := commercial->'allowed_regions';
        regions_known := public.growth_live_readiness_nonempty_text_array(
            declared_regions
        );
        IF NOT regions_known THEN
            reasons := reasons || jsonb_build_array('DELIVERY_REGION_UNKNOWN');
        END IF;
        IF NOT public.growth_live_readiness_nonnegative_number(commercial->'moq') THEN
            reasons := reasons || jsonb_build_array('MOQ_UNKNOWN');
        END IF;
        IF NOT public.growth_live_readiness_nonnegative_number(
            commercial->'lead_time_days'
        ) THEN
            reasons := reasons || jsonb_build_array('LEAD_TIME_UNKNOWN');
        END IF;
        IF regions_known AND jsonb_array_length(allowed_regions) > 0
           AND NOT EXISTS (
                SELECT 1
                  FROM jsonb_array_elements_text(declared_regions) AS declared
                  JOIN jsonb_array_elements_text(allowed_regions) AS allowed
                    ON allowed = declared
           ) THEN
            gates := gates || jsonb_build_array(jsonb_build_object(
                'gate_code', 'COMMERCIAL_CONSTRAINTS', 'outcome', 'FAIL',
                'reason_codes', jsonb_build_array('MANDATE_REGION_NOT_DELIVERABLE') || reasons
            ));
        ELSIF jsonb_array_length(reasons) > 0 THEN
            gates := gates || jsonb_build_array(jsonb_build_object(
                'gate_code', 'COMMERCIAL_CONSTRAINTS', 'outcome', 'UNKNOWN',
                'reason_codes', reasons
            ));
        ELSE
            gates := gates || jsonb_build_array(jsonb_build_object(
                'gate_code', 'COMMERCIAL_CONSTRAINTS', 'outcome', 'PASS',
                'reason_codes', '[]'::jsonb
            ));
        END IF;
    END IF;

    certification := document->'certification_snapshot';
    IF certification->'scope_known' IS DISTINCT FROM 'true'::jsonb THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'CERTIFICATION_SCOPE', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('CERTIFICATION_SCOPE_UNKNOWN')
        ));
    ELSE
        IF certification ? 'external_claim_allowed' THEN
            outbound_allowed := certification->'external_claim_allowed';
        ELSE
            outbound_allowed := certification->'outbound_claim_allowed';
        END IF;
        IF certification->>'claim_policy' = 'NO_CLAIM'
           OR outbound_allowed = 'false'::jsonb THEN
            gates := gates || jsonb_build_array(jsonb_build_object(
                'gate_code', 'CERTIFICATION_SCOPE', 'outcome', 'PASS',
                'reason_codes', '[]'::jsonb
            ));
        ELSIF outbound_allowed IS DISTINCT FROM 'true'::jsonb THEN
            gates := gates || jsonb_build_array(jsonb_build_object(
                'gate_code', 'CERTIFICATION_SCOPE', 'outcome', 'UNKNOWN',
                'reason_codes', jsonb_build_array(
                    'CERTIFICATION_OUTBOUND_POLICY_UNKNOWN'
                )
            ));
        ELSE
            scopes_explicit :=
                public.growth_live_readiness_nonempty_text_array(
                    certification->'outbound_scopes'
                )
                OR public.growth_live_readiness_nonempty_object(
                    certification->'scopes'
                );
            IF NOT scopes_explicit THEN
                gates := gates || jsonb_build_array(jsonb_build_object(
                    'gate_code', 'CERTIFICATION_SCOPE', 'outcome', 'UNKNOWN',
                    'reason_codes', jsonb_build_array(
                        'CERTIFICATION_OUTBOUND_SCOPE_UNKNOWN'
                    )
                ));
            ELSIF jsonb_typeof(certification->'evidence_ids')
                      IS DISTINCT FROM 'array'
                  OR jsonb_array_length(certification->'evidence_ids') = 0
                  OR EXISTS (
                      SELECT 1 FROM jsonb_array_elements(
                          certification->'evidence_ids'
                      ) AS evidence_id
                       WHERE NOT public.growth_live_readiness_nonempty_text(
                           evidence_id
                       )
                  ) THEN
                gates := gates || jsonb_build_array(jsonb_build_object(
                    'gate_code', 'CERTIFICATION_SCOPE', 'outcome', 'UNKNOWN',
                    'reason_codes', jsonb_build_array('CERTIFICATION_EVIDENCE_UNKNOWN')
                ));
            ELSIF EXISTS (
                SELECT 1 FROM jsonb_array_elements_text(
                    certification->'evidence_ids'
                ) AS evidence_id
                 WHERE NOT evidence_id = ANY(evidence_ids)
            ) THEN
                gates := gates || jsonb_build_array(jsonb_build_object(
                    'gate_code', 'CERTIFICATION_SCOPE', 'outcome', 'FAIL',
                    'reason_codes', jsonb_build_array(
                        'CERTIFICATION_EVIDENCE_UNRESOLVED'
                    )
                ));
            ELSE
                gates := gates || jsonb_build_array(jsonb_build_object(
                    'gate_code', 'CERTIFICATION_SCOPE', 'outcome', 'PASS',
                    'reason_codes', '[]'::jsonb
                ));
            END IF;
        END IF;
    END IF;

    capacity := document->'capacity_snapshot';
    IF capacity->>'status' = 'UNAVAILABLE' THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'CAPACITY', 'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('CAPACITY_UNAVAILABLE')
        ));
    ELSIF capacity->>'status' IN ('UNKNOWN', 'CONSTRAINED') THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'CAPACITY', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('CAPACITY_REQUIRES_REVIEW')
        ));
    ELSE
        reasons := '[]'::jsonb;
        IF NOT public.growth_live_readiness_positive_number(capacity->'quantity') THEN
            reasons := reasons || jsonb_build_array('CAPACITY_QUANTITY_UNKNOWN');
        END IF;
        IF NOT public.growth_live_readiness_nonempty_text(capacity->'unit') THEN
            reasons := reasons || jsonb_build_array('CAPACITY_UNIT_UNKNOWN');
        END IF;
        IF NOT (
            public.growth_live_readiness_nonempty_text(capacity->'period')
            OR public.growth_live_readiness_positive_number(
                capacity->'horizon_days'
            )
        ) THEN
            reasons := reasons || jsonb_build_array('CAPACITY_PERIOD_UNKNOWN');
        END IF;
        source_ref := capacity->>'source_ref';
        IF NOT public.growth_live_readiness_nonempty_text(
            capacity->'source_ref'
        ) THEN
            reasons := reasons || jsonb_build_array('CAPACITY_SOURCE_UNKNOWN');
        ELSIF source_ref NOT LIKE 'evidence:%'
              OR NOT substring(source_ref FROM 10) = ANY(evidence_ids) THEN
            reasons := reasons || jsonb_build_array('CAPACITY_SOURCE_UNVERIFIED');
        END IF;
        as_of := public.growth_live_readiness_parse_timestamptz(capacity->>'as_of');
        valid_until := public.growth_live_readiness_parse_timestamptz(
            capacity->>'valid_until'
        );
        snapshot_time := public.growth_live_readiness_parse_timestamptz(
            document->>'created_at'
        );
        IF as_of IS NULL OR valid_until IS NULL THEN
            reasons := reasons || jsonb_build_array('CAPACITY_FRESHNESS_UNKNOWN');
        ELSIF snapshot_time IS NULL
              OR evaluated_at < snapshot_time
              OR as_of > snapshot_time
              OR valid_until <= evaluated_at
              OR valid_until <= as_of
              OR evaluated_at - as_of > interval '90 days'
              OR valid_until - as_of > interval '90 days' THEN
            reasons := reasons || jsonb_build_array('CAPACITY_FRESHNESS_INVALID');
        END IF;
        IF jsonb_array_length(reasons) > 0 THEN
            gates := gates || jsonb_build_array(jsonb_build_object(
                'gate_code', 'CAPACITY', 'outcome', 'UNKNOWN',
                'reason_codes', reasons
            ));
        ELSE
            gates := gates || jsonb_build_array(jsonb_build_object(
                'gate_code', 'CAPACITY', 'outcome', 'PASS',
                'reason_codes', '[]'::jsonb
            ));
        END IF;
    END IF;

    assets := document->'asset_summary';
    IF assets->'page_payload_ready' IS DISTINCT FROM 'true'::jsonb
       OR NOT public.growth_live_readiness_positive_number(
              assets->'public_qa_passed_image_count'
          ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'PAGE_MEDIA', 'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('NO_PAGE_READY_MEDIA')
        ));
    ELSE
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'PAGE_MEDIA', 'outcome', 'PASS',
            'reason_codes', '[]'::jsonb
        ));
    END IF;

    capabilities := document->'cta_capabilities';
    IF jsonb_array_length(capabilities) = 0 THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'CTA', 'outcome', 'UNKNOWN',
            'reason_codes', jsonb_build_array('CTA_CAPABILITY_UNKNOWN')
        ));
    ELSIF EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(capabilities) AS capability
         WHERE capability NOT IN (
            'DRAWING_UPLOAD',
            'INQUIRY_SUBMISSION',
            'SAMPLE_REQUEST',
            'SPEC_SELECTION',
            'TECHNICAL_CONFIRMATION'
         )
    ) THEN
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'CTA', 'outcome', 'FAIL',
            'reason_codes', jsonb_build_array('CTA_CAPABILITY_NOT_ALLOWED')
        ));
    ELSE
        gates := gates || jsonb_build_array(jsonb_build_object(
            'gate_code', 'CTA', 'outcome', 'PASS',
            'reason_codes', '[]'::jsonb
        ));
    END IF;
    RETURN gates;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_reject_live_readiness_mutation()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
BEGIN
    RAISE EXCEPTION USING
        ERRCODE = '23514',
        MESSAGE = format('%s is an append-only LIVE readiness ledger', TG_TABLE_NAME);
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_readiness_run()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    expected_scope jsonb;
    requested_count integer;
    snapshot_count integer;
    item_count integer;
    assessment_count integer;
    gate_count integer;
    referenced_gate_count integer;
    distinct_referenced_gate_count integer;
    validate_actor_scope boolean := false;
    locked_organization_type text;
    locked_organization_status text;
    locked_membership_role text;
    locked_membership_active boolean;
    database_freeze_time timestamptz;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE readiness runs cannot be deleted';
    END IF;

    -- The database owns attempt start time.  A client-supplied value checked
    -- against a short freshness window is both forgeable and flaky after lock
    -- waits or wall-clock corrections.  The BEFORE trigger overwrites it for
    -- the only two transitions that start work; same-generation updates remain
    -- immutable below.
    IF TG_OP = 'INSERT' THEN
        NEW.started_at := clock_timestamp();
    ELSIF NEW.attempt_generation = OLD.attempt_generation + 1
          AND NEW.status = 'RUNNING' THEN
        NEW.started_at := clock_timestamp();
    END IF;
    IF TG_OP = 'UPDATE'
       AND NEW.attempt_generation = OLD.attempt_generation THEN
        IF OLD.evaluated_at IS NULL
           AND NEW.evaluated_at IS NOT NULL
           AND OLD.status = 'RUNNING'
           AND NEW.status = 'RUNNING' THEN
            database_freeze_time := clock_timestamp();
            IF NEW.reservation_document = '{}'::jsonb
               OR NEW.reservation_expires_at IS NULL
               OR NEW.reservation_expires_at <= database_freeze_time THEN
                RAISE EXCEPTION USING ERRCODE = '23514',
                    MESSAGE = 'LIVE readiness evaluation requires a current reservation';
            END IF;
            NEW.evaluated_at := database_freeze_time;
            NEW.evaluation_transaction_id := txid_current();
        ELSIF NEW.evaluated_at IS DISTINCT FROM OLD.evaluated_at
              OR NEW.evaluation_transaction_id IS DISTINCT FROM
                 OLD.evaluation_transaction_id THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'LIVE readiness evaluation fence can only be frozen once per generation';
        END IF;
    END IF;

    IF NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.authorization_effect <> 'NONE'
       OR NEW.eligible_for_live_study
       OR NEW.provider_access_allowed
       OR NEW.customer_side_effects_allowed
       OR NEW.source_fetch_allowed
       OR NEW.delivery_limit <> 0
       OR NEW.budget_limit <> 0
       OR NEW.rule_bundle_version <> 'STRICT_V2' THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE readiness run cannot carry authorization or side effects';
    END IF;

    IF TG_OP = 'INSERT' THEN
        validate_actor_scope := true;
    ELSIF NEW.attempt_generation IS DISTINCT FROM OLD.attempt_generation
          OR NEW.status = 'COMPLETED'
          OR (
              OLD.evaluated_at IS NULL
              AND NEW.evaluated_at IS NOT NULL
              AND OLD.status = 'RUNNING'
              AND NEW.status = 'RUNNING'
          ) THEN
        validate_actor_scope := true;
    END IF;
    PERFORM 1
      FROM public.portfolio_catalogorganizationlink AS link
     WHERE link.id = NEW.catalog_organization_link_id
       AND link.organization_id = NEW.organization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE readiness run Catalog link organization mismatch';
    END IF;

    -- The run row is already locked by the INSERT/UPDATE that fires this
    -- trigger.  Lock the mutable authority rows in one fixed order and hold
    -- both locks until transaction end.  A plain EXISTS check is not a
    -- completion fence: a concurrent suspension or membership revocation can
    -- otherwise commit after the check but before this transaction commits.
    IF validate_actor_scope THEN
        SELECT organization.type, organization.status
          INTO locked_organization_type, locked_organization_status
          FROM public.organizations_organization AS organization
         WHERE organization.id = NEW.organization_id
         FOR UPDATE OF organization;
        IF NOT FOUND
           OR locked_organization_type <> 'SUPPLIER'
           OR locked_organization_status <> 'ACTIVE' THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'LIVE readiness requires an active supplier and authorized operator';
        END IF;

        SELECT membership.role, membership.is_active
          INTO locked_membership_role, locked_membership_active
          FROM public.organizations_membership AS membership
         WHERE membership.organization_id = NEW.organization_id
           AND membership.user_id = NEW.requested_by_id
         FOR UPDATE OF membership;
        IF NOT FOUND
           OR NOT locked_membership_active
           OR locked_membership_role NOT IN ('ORG_ADMIN', 'OPERATOR') THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'LIVE readiness requires an active supplier and authorized operator';
        END IF;
    END IF;

    IF jsonb_typeof(NEW.requested_product_ids) IS DISTINCT FROM 'array'
       OR jsonb_array_length(NEW.requested_product_ids) NOT BETWEEN 1 AND 50
       OR EXISTS (
            SELECT 1
              FROM jsonb_array_elements(NEW.requested_product_ids) AS value
             WHERE jsonb_typeof(value) IS DISTINCT FROM 'string'
                OR value #>> '{}' !~
                   '^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
       )
       OR (
            SELECT count(*) <> count(DISTINCT value #>> '{}')
              FROM jsonb_array_elements(NEW.requested_product_ids) AS value
       )
       OR NEW.requested_product_ids <> (
            SELECT jsonb_agg(value ORDER BY value #>> '{}')
              FROM jsonb_array_elements(NEW.requested_product_ids) AS value
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'requested_product_ids must be unique canonical ordered UUIDs';
    END IF;

    IF jsonb_typeof(NEW.allowed_regions) IS DISTINCT FROM 'array'
       OR jsonb_array_length(NEW.allowed_regions) < 1
       OR EXISTS (
            SELECT 1
              FROM jsonb_array_elements(NEW.allowed_regions) AS value
             WHERE NOT public.growth_live_readiness_nonempty_text(value)
       )
       OR (
            SELECT count(*) <> count(DISTINCT value #>> '{}')
              FROM jsonb_array_elements(NEW.allowed_regions) AS value
       )
       OR NEW.allowed_regions <> (
            SELECT jsonb_agg(value ORDER BY value #>> '{}')
              FROM jsonb_array_elements(NEW.allowed_regions) AS value
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'allowed_regions must be unique non-empty ordered strings';
    END IF;

    expected_scope := jsonb_build_object(
        'schema', 'live-readiness-scope-v1',
        'purpose', 'PRODUCT_READINESS_ONLY',
        'authorization_effect', 'NONE',
        'eligible_for_live_study', false,
        'requested_product_ids', NEW.requested_product_ids,
        'allowed_regions', NEW.allowed_regions,
        'provider_access_allowed', false,
        'customer_side_effects_allowed', false,
        'source_fetch_allowed', false,
        'delivery_limit', 0,
        'budget_limit', '0.0000'
    );
    IF NEW.scope_document IS DISTINCT FROM expected_scope
       OR public.growth_live_readiness_canonical_sha256(NEW.scope_document)
          IS DISTINCT FROM NEW.scope_hash THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE readiness scope document is not canonical';
    END IF;
    IF (NEW.reservation_document = '{}'::jsonb) <> (NEW.reservation_hash = '')
       OR (NEW.reservation_hash = '') <> (NEW.reservation_expires_at IS NULL) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE readiness reservation fields must coexist';
    END IF;
    IF NEW.reservation_document <> '{}'::jsonb
       AND (
            jsonb_typeof(NEW.reservation_document) IS DISTINCT FROM 'object'
            OR (SELECT count(*) FROM jsonb_object_keys(NEW.reservation_document)) <> 18
            OR public.growth_live_readiness_canonical_sha256(
                   NEW.reservation_document
               ) IS DISTINCT FROM NEW.reservation_hash
            OR NEW.reservation_document->>'schema'
               IS DISTINCT FROM 'live-readiness-reservation-v1'
            OR NEW.reservation_document->>'run_id' IS DISTINCT FROM NEW.id::text
            OR NEW.reservation_document->>'organization_id'
               IS DISTINCT FROM NEW.organization_id::text
            OR NEW.reservation_document->>'catalog_organization_link_id'
               IS DISTINCT FROM NEW.catalog_organization_link_id::text
            OR NEW.reservation_document->>'scope_hash'
               IS DISTINCT FROM NEW.scope_hash
            OR NEW.reservation_document->>'rule_bundle'
               IS DISTINCT FROM 'STRICT_V2'
            OR NEW.reservation_document->>'authorization_effect'
               IS DISTINCT FROM 'NONE'
            OR NEW.reservation_document->'eligible_for_live_study'
               IS DISTINCT FROM 'false'::jsonb
            OR (NEW.reservation_document->>'reservation_expires_at')::timestamptz
               IS DISTINCT FROM NEW.reservation_expires_at
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE readiness reservation document is not canonical';
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'RUNNING'
           OR NEW.attempt_generation <> 1
           OR NEW.completed_at IS NOT NULL
           OR NEW.evaluated_at IS NOT NULL
           OR NEW.evaluation_transaction_id IS NOT NULL
           OR NEW.catalog_cursor <> ''
           OR NEW.completed_event_cursor <> 0
           OR NEW.observed_high_water_cursor <> 0
           OR NEW.result_counts <> '{}'::jsonb THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'new LIVE readiness run must start from the empty RUNNING state';
        END IF;
        RETURN NEW;
    END IF;

    IF NEW.organization_id IS DISTINCT FROM OLD.organization_id
       OR NEW.execution_mode IS DISTINCT FROM OLD.execution_mode
       OR NEW.simulation IS DISTINCT FROM OLD.simulation
       OR NEW.correlation_id IS DISTINCT FROM OLD.correlation_id
       OR NEW.authorization_effect IS DISTINCT FROM OLD.authorization_effect
       OR NEW.catalog_organization_link_id IS DISTINCT FROM OLD.catalog_organization_link_id
       OR NEW.requested_by_id IS DISTINCT FROM OLD.requested_by_id
       OR NEW.idempotency_key IS DISTINCT FROM OLD.idempotency_key
       OR NEW.request_hash IS DISTINCT FROM OLD.request_hash
       OR NEW.requested_product_ids IS DISTINCT FROM OLD.requested_product_ids
       OR NEW.allowed_regions IS DISTINCT FROM OLD.allowed_regions
       OR NEW.scope_document IS DISTINCT FROM OLD.scope_document
       OR NEW.scope_hash IS DISTINCT FROM OLD.scope_hash
       OR NEW.rule_bundle_version IS DISTINCT FROM OLD.rule_bundle_version
       OR NEW.eligible_for_live_study IS DISTINCT FROM OLD.eligible_for_live_study
       OR NEW.provider_access_allowed IS DISTINCT FROM OLD.provider_access_allowed
       OR NEW.customer_side_effects_allowed IS DISTINCT FROM OLD.customer_side_effects_allowed
       OR NEW.source_fetch_allowed IS DISTINCT FROM OLD.source_fetch_allowed
       OR NEW.delivery_limit IS DISTINCT FROM OLD.delivery_limit
       OR NEW.budget_limit IS DISTINCT FROM OLD.budget_limit THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE readiness request and safety scope are immutable';
    END IF;

    IF OLD.status = 'COMPLETED' THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'completed LIVE readiness runs are immutable';
    END IF;
    IF NEW.attempt_generation = OLD.attempt_generation THEN
        IF NEW.started_at IS DISTINCT FROM OLD.started_at THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'started_at is immutable within one readiness generation';
        END IF;
        IF OLD.status = 'RUNNING'
           AND NEW.status NOT IN ('RUNNING', 'COMPLETED', 'STALE', 'FAILED') THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'invalid LIVE readiness run transition';
        ELSIF OLD.status IN ('STALE', 'FAILED')
              AND NEW.status NOT IN ('STALE', 'FAILED') THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'terminal readiness retry must increment generation';
        END IF;
    ELSIF NEW.attempt_generation = OLD.attempt_generation + 1
          AND NEW.status = 'RUNNING' THEN
        IF EXISTS (
            SELECT 1 FROM public.portfolio_liveportfoliosnapshot
             WHERE readiness_run_id = OLD.id
        )
           OR NEW.reservation_document <> '{}'::jsonb
           OR NEW.reservation_hash <> ''
           OR NEW.reservation_expires_at IS NOT NULL
           OR NEW.catalog_cursor <> ''
           OR NEW.completed_event_cursor <> 0
           OR NEW.observed_high_water_cursor <> 0
           OR NEW.evaluated_at IS NOT NULL
           OR NEW.evaluation_transaction_id IS NOT NULL
           OR NEW.result_counts <> '{}'::jsonb
           OR NEW.completed_at IS NOT NULL THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'retry generation must reset all materialization state';
        END IF;
    ELSE
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'invalid LIVE readiness attempt generation transition';
    END IF;

    IF NEW.status = 'COMPLETED' THEN
        requested_count := jsonb_array_length(NEW.requested_product_ids);
        SELECT count(*) INTO snapshot_count
          FROM public.portfolio_liveportfoliosnapshot
         WHERE readiness_run_id = NEW.id
           AND organization_id = NEW.organization_id
           AND correlation_id = NEW.correlation_id;
        SELECT count(*) INTO item_count
          FROM public.portfolio_liveportfoliosnapshotitem AS item
          JOIN public.portfolio_liveportfoliosnapshot AS snapshot
            ON snapshot.id = item.portfolio_snapshot_id
         WHERE snapshot.readiness_run_id = NEW.id
           AND item.organization_id = NEW.organization_id
           AND item.correlation_id = NEW.correlation_id;
        SELECT count(*) INTO assessment_count
          FROM public.portfolio_liveproductpromotionassessment
         WHERE readiness_run_id = NEW.id
           AND organization_id = NEW.organization_id
           AND correlation_id = NEW.correlation_id;
        SELECT count(*) INTO gate_count
          FROM public.portfolio_liveproductpromotiongateresult
         WHERE readiness_run_id = NEW.id
           AND organization_id = NEW.organization_id
           AND correlation_id = NEW.correlation_id;
        SELECT count(gate_id)::integer,
               count(DISTINCT gate_id #>> '{}')::integer
          INTO referenced_gate_count, distinct_referenced_gate_count
          FROM public.portfolio_liveproductpromotionassessment AS assessment
          LEFT JOIN LATERAL jsonb_array_elements(assessment.gate_result_ids)
                    AS gate_id ON true
         WHERE assessment.readiness_run_id = NEW.id
           AND assessment.organization_id = NEW.organization_id
           AND assessment.correlation_id = NEW.correlation_id;
        IF NEW.completed_at IS NULL
           OR NEW.evaluated_at IS NULL
           OR NEW.evaluation_transaction_id IS DISTINCT FROM txid_current()
           OR NEW.completed_at IS DISTINCT FROM NEW.evaluated_at
           OR NEW.reservation_expires_at IS NULL
           OR NEW.reservation_expires_at <= clock_timestamp()
           OR NEW.catalog_cursor = ''
           OR NEW.completed_event_cursor <> NEW.observed_high_water_cursor
           OR snapshot_count <> 1
           OR item_count <> requested_count
           OR assessment_count <> requested_count
           OR EXISTS (
                SELECT 1
                  FROM jsonb_array_elements_text(NEW.requested_product_ids)
                       AS requested(product_id)
                  LEFT JOIN public.portfolio_liveproductpromotionassessment AS assessment
                    ON assessment.readiness_run_id = NEW.id
                   AND assessment.catalog_product_id::text = requested.product_id
                 GROUP BY requested.product_id
                HAVING count(assessment.id) <> 1
           )
           OR EXISTS (
                SELECT 1
                  FROM public.portfolio_liveproductpromotionassessment AS assessment
                 WHERE assessment.readiness_run_id = NEW.id
                   AND NOT NEW.requested_product_ids @>
                       jsonb_build_array(assessment.catalog_product_id::text)
           )
           OR gate_count <> referenced_gate_count
           OR gate_count <> distinct_referenced_gate_count
           OR EXISTS (
                SELECT 1
                  FROM public.portfolio_liveproductpromotiongateresult AS gate
                 WHERE gate.readiness_run_id = NEW.id
                   AND NOT EXISTS (
                        SELECT 1
                          FROM public.portfolio_liveproductpromotionassessment AS assessment,
                               LATERAL jsonb_array_elements(
                                   assessment.gate_result_ids
                               ) AS gate_id
                         WHERE assessment.readiness_run_id = NEW.id
                           AND gate_id #>> '{}' = gate.id::text
                   )
           )
           OR EXISTS (
                SELECT 1
                  FROM public.portfolio_liveportfoliosnapshot AS snapshot
                  CROSS JOIN LATERAL jsonb_array_elements(snapshot.product_index)
                             WITH ORDINALITY AS frozen(value, ordinality)
                  LEFT JOIN public.portfolio_liveportfoliosnapshotitem AS item
                    ON item.portfolio_snapshot_id = snapshot.id
                   AND item.ordinal = frozen.ordinality
                  LEFT JOIN public.portfolio_portfolioreadmodel AS source
                    ON source.id = item.source_read_model_id
                 WHERE snapshot.readiness_run_id = NEW.id
                   AND (
                        item.id IS NULL
                        OR jsonb_typeof(frozen.value) IS DISTINCT FROM 'object'
                        OR (SELECT count(*) FROM jsonb_object_keys(frozen.value)) <> 15
                        OR frozen.value->>'product_id'
                           IS DISTINCT FROM item.catalog_product_id::text
                        OR frozen.value->>'snapshot_id'
                           IS DISTINCT FROM item.catalog_snapshot_id::text
                        OR (frozen.value->>'snapshot_version')::bigint
                           IS DISTINCT FROM item.catalog_snapshot_version
                        OR (frozen.value->>'sequence')::bigint
                           IS DISTINCT FROM item.sequence
                        OR frozen.value->>'name' IS DISTINCT FROM item.product_name
                        OR frozen.value->>'model_number'
                           IS DISTINCT FROM item.model_number
                        OR frozen.value->>'category' IS DISTINCT FROM item.category
                        OR frozen.value->>'status'
                           IS DISTINCT FROM item.publication_status
                        OR frozen.value->'claim_summary'
                           IS DISTINCT FROM item.claim_summary
                        OR frozen.value->'commercial_summary'
                           IS DISTINCT FROM item.commercial_summary
                        OR frozen.value->>'capacity_status'
                           IS DISTINCT FROM item.capacity_status
                        OR frozen.value->'certification_summary'
                           IS DISTINCT FROM item.certification_summary
                        OR frozen.value->'asset_summary'
                           IS DISTINCT FROM item.asset_summary
                        OR frozen.value->>'content_hash'
                           IS DISTINCT FROM item.index_content_hash
                        OR (frozen.value->>'updated_at')::timestamptz
                           IS DISTINCT FROM source.catalog_updated_at
                   )
           )
           OR NOT EXISTS (
                SELECT 1
                  FROM public.portfolio_liveportfoliosnapshot AS snapshot
                 WHERE snapshot.readiness_run_id = NEW.id
                   AND snapshot.catalog_cursor = NEW.catalog_cursor
                   AND snapshot.completed_event_cursor = NEW.completed_event_cursor
                   AND snapshot.observed_high_water_cursor = NEW.observed_high_water_cursor
                   AND snapshot.evaluated_at = NEW.evaluated_at
                   AND snapshot.canonical_document->>'reservation_hash'
                       IS NOT DISTINCT FROM NEW.reservation_hash
           ) THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'completed LIVE readiness run lacks a complete frozen ledger';
        END IF;
    ELSIF NEW.completed_at IS NOT NULL THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'only completed LIVE readiness runs may carry completed_at';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_portfolio_snapshot()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    run_row public.portfolio_livereadinessrun%ROWTYPE;
    expected_document jsonb;
BEGIN
    SELECT * INTO run_row
      FROM public.portfolio_livereadinessrun
     WHERE id = NEW.readiness_run_id
     FOR UPDATE;
    expected_document := jsonb_build_object(
        'schema', 'live-portfolio-snapshot-v1',
        'readiness_run_id', NEW.readiness_run_id::text,
        'organization_id', NEW.organization_id::text,
        'catalog_organization_link_id', NEW.catalog_organization_link_id::text,
        'catalog_cursor', NEW.catalog_cursor,
        'completed_event_cursor', NEW.completed_event_cursor,
        'observed_high_water_cursor', NEW.observed_high_water_cursor,
        'scope_hash', run_row.scope_hash,
        'reservation_hash', run_row.reservation_hash,
        'rule_bundle', 'STRICT_V2',
        'evaluated_at', NEW.canonical_document->>'evaluated_at',
        'product_index', NEW.product_index,
        'authorization_effect', 'NONE',
        'eligible_for_live_study', false
    );
    IF NOT FOUND
       OR run_row.status <> 'RUNNING'
       OR run_row.evaluation_transaction_id IS DISTINCT FROM txid_current()
       OR NEW.organization_id <> run_row.organization_id
       OR NEW.correlation_id <> run_row.correlation_id
       OR NEW.catalog_organization_link_id <> run_row.catalog_organization_link_id
       OR NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.authorization_effect <> 'NONE'
       OR jsonb_typeof(NEW.product_index) IS DISTINCT FROM 'array'
       OR jsonb_array_length(NEW.product_index) <> NEW.indexed_product_count
       OR NEW.indexed_product_count <> jsonb_array_length(run_row.requested_product_ids)
       OR NEW.completed_event_cursor <> NEW.observed_high_water_cursor
       OR NEW.evaluated_at IS DISTINCT FROM run_row.evaluated_at
       OR run_row.reservation_document = '{}'::jsonb
       OR run_row.reservation_expires_at IS NULL
       OR run_row.reservation_expires_at <= NEW.evaluated_at
       OR run_row.reservation_expires_at <= clock_timestamp()
       OR run_row.reservation_document->>'portfolio_cursor'
          IS DISTINCT FROM NEW.catalog_cursor
       OR (run_row.reservation_document->>'last_event_cursor')::bigint
          IS DISTINCT FROM NEW.completed_event_cursor
       OR (run_row.reservation_document->>'observed_high_water_cursor')::bigint
          IS DISTINCT FROM NEW.observed_high_water_cursor
       OR jsonb_typeof(NEW.canonical_document) IS DISTINCT FROM 'object'
       OR NEW.canonical_document IS DISTINCT FROM expected_document
       OR (NEW.canonical_document->>'evaluated_at')::timestamptz
          IS DISTINCT FROM NEW.evaluated_at
       OR public.growth_live_readiness_canonical_sha256(NEW.canonical_document)
          IS DISTINCT FROM NEW.content_hash
       OR NOT EXISTS (
            SELECT 1
              FROM public.portfolio_catalogorganizationlink AS link
             WHERE link.id = NEW.catalog_organization_link_id
               AND link.organization_id = NEW.organization_id
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE portfolio snapshot lineage or reservation mismatch';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_portfolio_snapshot_item()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    snapshot_row public.portfolio_liveportfoliosnapshot%ROWTYPE;
    source_row public.portfolio_portfolioreadmodel%ROWTYPE;
    run_row public.portfolio_livereadinessrun%ROWTYPE;
BEGIN
    SELECT * INTO snapshot_row
      FROM public.portfolio_liveportfoliosnapshot
     WHERE id = NEW.portfolio_snapshot_id;
    SELECT * INTO source_row
     FROM public.portfolio_portfolioreadmodel
     WHERE id = NEW.source_read_model_id;
    SELECT * INTO run_row
      FROM public.portfolio_livereadinessrun
     WHERE id = snapshot_row.readiness_run_id
     FOR UPDATE;
    IF snapshot_row.id IS NULL
       OR source_row.id IS NULL
       OR NEW.organization_id <> snapshot_row.organization_id
       OR NEW.correlation_id <> snapshot_row.correlation_id
       OR NEW.organization_id <> source_row.organization_id
       OR source_row.catalog_organization_link_id <>
          snapshot_row.catalog_organization_link_id
       OR NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.authorization_effect <> 'NONE'
       OR NEW.catalog_product_id <> source_row.catalog_product_id
       OR NEW.catalog_snapshot_id <> source_row.catalog_snapshot_id
       OR NEW.catalog_snapshot_version <> source_row.catalog_snapshot_version
       OR NEW.sequence <> source_row.sequence
       OR NEW.product_name <> source_row.product_name
       OR NEW.model_number IS DISTINCT FROM source_row.model_number
       OR NEW.category IS DISTINCT FROM source_row.category
       OR NEW.publication_status <> source_row.publication_status
       OR NEW.claim_summary <> source_row.claim_summary
       OR NEW.commercial_summary <> source_row.commercial_summary
       OR NEW.capacity_status <> source_row.capacity_status
       OR NEW.certification_summary <> source_row.certification_summary
       OR NEW.asset_summary <> source_row.asset_summary
       OR NEW.index_content_hash <> source_row.content_hash
       OR run_row.id IS NULL
       OR run_row.status <> 'RUNNING'
       OR run_row.evaluation_transaction_id IS DISTINCT FROM txid_current()
       OR run_row.reservation_expires_at IS NULL
       OR run_row.reservation_expires_at <= clock_timestamp()
       OR snapshot_row.canonical_document->>'reservation_hash'
          IS DISTINCT FROM run_row.reservation_hash
       OR run_row.organization_id <> NEW.organization_id
       OR run_row.correlation_id <> NEW.correlation_id
       OR NOT run_row.requested_product_ids @>
              jsonb_build_array(NEW.catalog_product_id::text) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE snapshot item must exactly match its tenant Catalog projection';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_product_snapshot()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    snapshot_row public.portfolio_liveportfoliosnapshot%ROWTYPE;
    item_row public.portfolio_liveportfoliosnapshotitem%ROWTYPE;
    run_row public.portfolio_livereadinessrun%ROWTYPE;
    catalog_org uuid;
BEGIN
    SELECT * INTO snapshot_row
      FROM public.portfolio_liveportfoliosnapshot
     WHERE id = NEW.portfolio_snapshot_id;
    SELECT * INTO item_row
     FROM public.portfolio_liveportfoliosnapshotitem
     WHERE id = NEW.portfolio_snapshot_item_id;
    SELECT * INTO run_row
      FROM public.portfolio_livereadinessrun
     WHERE id = snapshot_row.readiness_run_id
     FOR UPDATE;
    SELECT catalog_organization_id INTO catalog_org
      FROM public.portfolio_catalogorganizationlink
     WHERE id = snapshot_row.catalog_organization_link_id;
    IF snapshot_row.id IS NULL
       OR item_row.id IS NULL
       OR NEW.organization_id <> snapshot_row.organization_id
       OR NEW.organization_id <> item_row.organization_id
       OR NEW.correlation_id <> snapshot_row.correlation_id
       OR NEW.correlation_id <> item_row.correlation_id
       OR NEW.portfolio_snapshot_id <> item_row.portfolio_snapshot_id
       OR NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.authorization_effect <> 'NONE'
       OR NEW.catalog_product_id <> item_row.catalog_product_id
       OR NEW.catalog_snapshot_id <> item_row.catalog_snapshot_id
       OR NEW.catalog_snapshot_version <> item_row.catalog_snapshot_version
       OR NEW.sequence <> item_row.sequence
       OR NEW.catalog_content_hash <> item_row.index_content_hash
       OR NEW.content_hash <> item_row.index_content_hash
       OR jsonb_typeof(NEW.catalog_source_document) IS DISTINCT FROM 'object'
       OR (SELECT count(*) FROM jsonb_object_keys(NEW.catalog_source_document)) <> 22
       OR octet_length(NEW.catalog_hash_canonical_json) NOT BETWEEN 1 AND 4194304
       OR NEW.catalog_hash_canonical_json::jsonb
          IS DISTINCT FROM NEW.catalog_source_document - 'content_hash'
       OR public.growth_live_readiness_text_sha256(
              NEW.catalog_hash_canonical_json
          ) IS DISTINCT FROM NEW.content_hash
       OR NEW.catalog_source_document->>'catalog_organization_id'
          IS DISTINCT FROM catalog_org::text
       OR NEW.catalog_source_document->>'catalog_product_id'
          IS DISTINCT FROM NEW.catalog_product_id::text
       OR NEW.catalog_source_document->>'snapshot_id'
          IS DISTINCT FROM NEW.catalog_snapshot_id::text
       OR (NEW.catalog_source_document->>'snapshot_version')::bigint
          IS DISTINCT FROM NEW.catalog_snapshot_version
       OR (NEW.catalog_source_document->>'sequence')::bigint
          IS DISTINCT FROM NEW.sequence
       OR NEW.catalog_source_document->>'contract_version'
          IS DISTINCT FROM NEW.contract_version
       OR NEW.catalog_source_document->>'publication_status'
          IS DISTINCT FROM NEW.publication_status
       OR NEW.catalog_source_document->>'product_name'
          IS DISTINCT FROM NEW.product_name
       OR NEW.catalog_source_document->>'model_number' IS DISTINCT FROM NEW.model_number
       OR NEW.catalog_source_document->>'category' IS DISTINCT FROM NEW.category
       OR NEW.catalog_source_document->'facts' IS DISTINCT FROM NEW.facts
       OR NEW.catalog_source_document->'approved_claims'
          IS DISTINCT FROM NEW.approved_claims
       OR NEW.catalog_source_document->'applications'
          IS DISTINCT FROM NEW.applications
       OR NEW.catalog_source_document->'technical_constraints'
          IS DISTINCT FROM NEW.technical_constraints
       OR NEW.catalog_source_document->'commercial_constraints'
          IS DISTINCT FROM NEW.commercial_constraints
       OR NEW.catalog_source_document->'capacity_snapshot'
          IS DISTINCT FROM NEW.capacity_snapshot
       OR NEW.catalog_source_document->'certification_snapshot'
          IS DISTINCT FROM NEW.certification_snapshot
       OR NEW.catalog_source_document->'asset_summary'
          IS DISTINCT FROM NEW.asset_summary
       OR NEW.catalog_source_document->'cta_capabilities'
          IS DISTINCT FROM NEW.cta_capabilities
       OR NEW.catalog_source_document->'evidence_refs'
          IS DISTINCT FROM NEW.evidence_refs
       OR NEW.catalog_source_document->>'content_hash'
          IS DISTINCT FROM NEW.content_hash
       OR (NEW.catalog_source_document->>'created_at')::timestamptz
          IS DISTINCT FROM NEW.catalog_created_at
       OR run_row.id IS NULL
       OR run_row.status <> 'RUNNING'
       OR run_row.evaluation_transaction_id IS DISTINCT FROM txid_current()
       OR run_row.reservation_expires_at IS NULL
       OR run_row.reservation_expires_at <= clock_timestamp()
       OR snapshot_row.canonical_document->>'reservation_hash'
          IS DISTINCT FROM run_row.reservation_hash THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE product snapshot identity or frozen payload mismatch';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_product_gate()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    item_row public.portfolio_liveportfoliosnapshotitem%ROWTYPE;
    run_row public.portfolio_livereadinessrun%ROWTYPE;
    portfolio_hash text;
    product_hash text;
    expected_document jsonb;
BEGIN
    SELECT * INTO run_row
      FROM public.portfolio_livereadinessrun
     WHERE id = NEW.readiness_run_id
     FOR UPDATE;
    SELECT item.* INTO item_row
      FROM public.portfolio_liveportfoliosnapshotitem AS item
     WHERE item.portfolio_snapshot_id = NEW.portfolio_snapshot_id
       AND item.catalog_product_id = NEW.catalog_product_id;
    SELECT content_hash INTO portfolio_hash
      FROM public.portfolio_liveportfoliosnapshot
     WHERE id = NEW.portfolio_snapshot_id;
    IF NEW.product_snapshot_id IS NOT NULL THEN
        SELECT content_hash INTO product_hash
          FROM public.portfolio_liveproductsnapshot
         WHERE id = NEW.product_snapshot_id;
    END IF;
    expected_document := jsonb_build_object(
        'schema', 'live-readiness-gate-v1',
        'run_id', NEW.readiness_run_id::text,
        'portfolio_snapshot_hash', portfolio_hash,
        'scope_hash', run_row.scope_hash,
        'catalog_product_id', NEW.catalog_product_id::text,
        'catalog_snapshot_id', NEW.catalog_snapshot_id::text,
        'catalog_snapshot_version', NEW.catalog_snapshot_version,
        'index_content_hash', NEW.index_content_hash,
        'product_snapshot_hash', product_hash,
        'assessment_version', NEW.assessment_version,
        'ordinal', NEW.ordinal,
        'stage', NEW.stage,
        'gate_code', NEW.gate_code,
        'outcome', NEW.outcome,
        'reason_codes', NEW.reason_codes,
        'rule_bundle', 'STRICT_V2',
        'evaluated_at', NEW.canonical_document->>'evaluated_at',
        'authorization_effect', 'NONE'
    );
    IF item_row.id IS NULL
       OR NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.authorization_effect <> 'NONE'
       OR NEW.rule_bundle_version <> 'STRICT_V2'
       OR NEW.stage NOT IN ('INDEX', 'FULL_SNAPSHOT')
       OR NEW.outcome NOT IN ('PASS', 'FAIL', 'UNKNOWN')
       OR NEW.organization_id <> item_row.organization_id
       OR NEW.correlation_id <> item_row.correlation_id
       OR NEW.catalog_snapshot_id <> item_row.catalog_snapshot_id
       OR NEW.catalog_snapshot_version <> item_row.catalog_snapshot_version
       OR NEW.index_content_hash <> item_row.index_content_hash
       OR run_row.id IS NULL
       OR run_row.status <> 'RUNNING'
       OR run_row.evaluation_transaction_id IS DISTINCT FROM txid_current()
       OR run_row.reservation_expires_at IS NULL
       OR run_row.reservation_expires_at <= clock_timestamp()
       OR run_row.organization_id <> NEW.organization_id
       OR run_row.correlation_id <> NEW.correlation_id
       OR jsonb_typeof(NEW.reason_codes) IS DISTINCT FROM 'array'
       OR EXISTS (
            SELECT 1 FROM jsonb_array_elements(NEW.reason_codes) AS reason
             WHERE NOT public.growth_live_readiness_nonempty_text(reason)
       )
       OR (
            SELECT count(*) <> count(DISTINCT reason #>> '{}')
              FROM jsonb_array_elements(NEW.reason_codes) AS reason
       )
       OR (NEW.outcome = 'PASS' AND jsonb_array_length(NEW.reason_codes) <> 0)
       OR (NEW.outcome <> 'PASS' AND jsonb_array_length(NEW.reason_codes) = 0)
       OR jsonb_typeof(NEW.canonical_document) IS DISTINCT FROM 'object'
       OR NEW.canonical_document IS DISTINCT FROM expected_document
       OR (NEW.canonical_document->>'evaluated_at')::timestamptz
          IS DISTINCT FROM NEW.evaluated_at
       OR public.growth_live_readiness_canonical_sha256(NEW.canonical_document)
          IS DISTINCT FROM NEW.content_hash
       OR NOT EXISTS (
            SELECT 1
              FROM public.portfolio_liveportfoliosnapshot AS snapshot
             WHERE snapshot.id = NEW.portfolio_snapshot_id
               AND snapshot.readiness_run_id = run_row.id
               AND snapshot.organization_id = NEW.organization_id
               AND snapshot.correlation_id = NEW.correlation_id
               AND snapshot.evaluated_at = NEW.evaluated_at
               AND snapshot.canonical_document->>'reservation_hash'
                   IS NOT DISTINCT FROM run_row.reservation_hash
       )
       OR (
            NEW.stage = 'INDEX'
            AND (
                NEW.product_snapshot_id IS NOT NULL
                OR NEW.outcome <> 'FAIL'
                OR NOT (
                    (NEW.gate_code = 'PUBLICATION'
                     AND NEW.reason_codes IN (
                        '["PRODUCT_NOT_PUBLISHED"]'::jsonb,
                        '["PRODUCT_ARCHIVED"]'::jsonb
                     ))
                    OR (NEW.gate_code = 'APPROVED_CLAIMS'
                        AND NEW.reason_codes = '["NO_APPROVED_CLAIMS"]'::jsonb)
                    OR (NEW.gate_code = 'CAPACITY'
                        AND NEW.reason_codes = '["CAPACITY_UNAVAILABLE"]'::jsonb)
                    OR (NEW.gate_code = 'PAGE_MEDIA'
                        AND NEW.reason_codes = '["NO_PAGE_READY_MEDIA"]'::jsonb)
                )
            )
       )
       OR (NEW.stage = 'FULL_SNAPSHOT' AND NEW.product_snapshot_id IS NULL)
       OR (
            NEW.stage = 'FULL_SNAPSHOT'
            AND NEW.gate_code NOT IN (
                'PUBLICATION',
                'MANDATE_SCOPE',
                'APPROVED_CLAIMS',
                'EVIDENCE_TRACEABILITY',
                'APPLICATIONS',
                'TECHNICAL_CONSTRAINTS',
                'COMMERCIAL_CONSTRAINTS',
                'CERTIFICATION_SCOPE',
                'CAPACITY',
                'PAGE_MEDIA',
                'CTA'
            )
       )
       OR (
            NEW.product_snapshot_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1
                  FROM public.portfolio_liveproductsnapshot AS product
                 WHERE product.id = NEW.product_snapshot_id
                   AND product.organization_id = NEW.organization_id
                   AND product.correlation_id = NEW.correlation_id
                   AND product.portfolio_snapshot_id = NEW.portfolio_snapshot_id
                   AND product.catalog_product_id = NEW.catalog_product_id
                   AND product.catalog_snapshot_id = NEW.catalog_snapshot_id
                   AND product.catalog_snapshot_version = NEW.catalog_snapshot_version
                   AND product.catalog_content_hash = NEW.index_content_hash
            )
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE promotion gate lineage or deterministic input mismatch';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION public.growth_enforce_live_product_assessment()
RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, public
AS $$
DECLARE
    item_row public.portfolio_liveportfoliosnapshotitem%ROWTYPE;
    run_row public.portfolio_livereadinessrun%ROWTYPE;
    gate_count integer;
    fail_count integer;
    unknown_count integer;
    gate_reasons text[];
    assessment_reasons text[];
    all_lineage_valid boolean;
    ordinals_valid boolean;
    full_stage_count integer;
    index_stage_count integer;
    portfolio_hash text;
    product_hash text;
    gate_hashes jsonb;
    expected_reason_codes jsonb;
    expected_document jsonb;
    actual_gate_values jsonb;
    expected_gate_values jsonb;
    frozen_index jsonb;
    frozen_index_count integer;
BEGIN
    SELECT * INTO run_row
      FROM public.portfolio_livereadinessrun
     WHERE id = NEW.readiness_run_id
     FOR UPDATE;
    SELECT item.* INTO item_row
      FROM public.portfolio_liveportfoliosnapshotitem AS item
     WHERE item.portfolio_snapshot_id = NEW.portfolio_snapshot_id
       AND item.catalog_product_id = NEW.catalog_product_id;
    SELECT content_hash INTO portfolio_hash
      FROM public.portfolio_liveportfoliosnapshot
     WHERE id = NEW.portfolio_snapshot_id;
    IF NEW.product_snapshot_id IS NOT NULL THEN
        SELECT content_hash INTO product_hash
          FROM public.portfolio_liveproductsnapshot
         WHERE id = NEW.product_snapshot_id;
    END IF;
    IF item_row.id IS NULL
       OR NEW.execution_mode <> 'LIVE'
       OR NEW.simulation
       OR NEW.authorization_effect <> 'NONE'
       OR NEW.eligible_for_live_study
       OR NEW.rule_bundle_version <> 'STRICT_V2'
       OR NEW.status NOT IN ('READY', 'NOT_READY', 'REVIEW_REQUIRED')
       OR NEW.organization_id <> item_row.organization_id
       OR NEW.correlation_id <> item_row.correlation_id
       OR NEW.catalog_snapshot_id <> item_row.catalog_snapshot_id
       OR NEW.catalog_snapshot_version <> item_row.catalog_snapshot_version
       OR NEW.index_content_hash <> item_row.index_content_hash
       OR run_row.id IS NULL
       OR run_row.status <> 'RUNNING'
       OR run_row.evaluation_transaction_id IS DISTINCT FROM txid_current()
       OR run_row.reservation_expires_at IS NULL
       OR run_row.reservation_expires_at <= clock_timestamp()
       OR run_row.organization_id <> NEW.organization_id
       OR run_row.correlation_id <> NEW.correlation_id
       OR jsonb_typeof(NEW.gate_result_ids) IS DISTINCT FROM 'array'
       OR jsonb_array_length(NEW.gate_result_ids) < 1
       OR EXISTS (
            SELECT 1 FROM jsonb_array_elements(NEW.gate_result_ids) AS gate_id
             WHERE jsonb_typeof(gate_id) IS DISTINCT FROM 'string'
                OR gate_id #>> '{}' !~
                   '^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
       )
       OR (
            SELECT count(*) <> count(DISTINCT gate_id #>> '{}')
              FROM jsonb_array_elements(NEW.gate_result_ids) AS gate_id
       )
       OR jsonb_typeof(NEW.reason_codes) IS DISTINCT FROM 'array'
       OR EXISTS (
            SELECT 1 FROM jsonb_array_elements(NEW.reason_codes) AS reason
             WHERE NOT public.growth_live_readiness_nonempty_text(reason)
       )
       OR (
            SELECT count(*) <> count(DISTINCT reason #>> '{}')
              FROM jsonb_array_elements(NEW.reason_codes) AS reason
       )
       OR NOT EXISTS (
            SELECT 1
              FROM public.portfolio_liveportfoliosnapshot AS snapshot
             WHERE snapshot.id = NEW.portfolio_snapshot_id
               AND snapshot.readiness_run_id = run_row.id
               AND snapshot.organization_id = NEW.organization_id
               AND snapshot.correlation_id = NEW.correlation_id
               AND snapshot.evaluated_at = NEW.evaluated_at
               AND snapshot.canonical_document->>'reservation_hash'
                   IS NOT DISTINCT FROM run_row.reservation_hash
       )
       OR (
            NEW.product_snapshot_id IS NOT NULL
            AND NOT EXISTS (
                SELECT 1
                  FROM public.portfolio_liveproductsnapshot AS product
                 WHERE product.id = NEW.product_snapshot_id
                   AND product.organization_id = NEW.organization_id
                   AND product.correlation_id = NEW.correlation_id
                   AND product.portfolio_snapshot_id = NEW.portfolio_snapshot_id
                   AND product.catalog_product_id = NEW.catalog_product_id
                   AND product.catalog_snapshot_id = NEW.catalog_snapshot_id
                   AND product.catalog_snapshot_version = NEW.catalog_snapshot_version
                   AND product.catalog_content_hash = NEW.index_content_hash
            )
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE promotion assessment scope or product lineage mismatch';
    END IF;

    WITH requested AS (
        SELECT gate_id #>> '{}' AS id_text, ordinality
          FROM jsonb_array_elements(NEW.gate_result_ids)
               WITH ORDINALITY AS input(gate_id, ordinality)
    ), matched AS (
        SELECT requested.ordinality, gate.*
          FROM requested
          JOIN public.portfolio_liveproductpromotiongateresult AS gate
            ON gate.id::text = requested.id_text
    )
    SELECT count(*),
           count(*) FILTER (WHERE outcome = 'FAIL'),
           count(*) FILTER (WHERE outcome = 'UNKNOWN'),
           bool_and(ordinal = ordinality),
           count(*) FILTER (WHERE stage = 'FULL_SNAPSHOT'),
           count(*) FILTER (WHERE stage = 'INDEX'),
           bool_and(
               organization_id = NEW.organization_id
               AND correlation_id = NEW.correlation_id
               AND readiness_run_id = NEW.readiness_run_id
               AND portfolio_snapshot_id = NEW.portfolio_snapshot_id
               AND catalog_product_id = NEW.catalog_product_id
               AND catalog_snapshot_id = NEW.catalog_snapshot_id
               AND catalog_snapshot_version = NEW.catalog_snapshot_version
               AND index_content_hash = NEW.index_content_hash
               AND assessment_version = NEW.assessment_version
               AND rule_bundle_version = NEW.rule_bundle_version
               AND evaluated_at = NEW.evaluated_at
               AND product_snapshot_id IS NOT DISTINCT FROM NEW.product_snapshot_id
           )
      INTO gate_count,
           fail_count,
           unknown_count,
           ordinals_valid,
           full_stage_count,
           index_stage_count,
           all_lineage_valid
      FROM matched;

    SELECT COALESCE(array_agg(DISTINCT reason ORDER BY reason), ARRAY[]::text[])
      INTO gate_reasons
      FROM public.portfolio_liveproductpromotiongateresult AS gate,
           LATERAL jsonb_array_elements_text(gate.reason_codes) AS reason
     WHERE gate.id::text IN (
        SELECT gate_id #>> '{}' FROM jsonb_array_elements(NEW.gate_result_ids) AS gate_id
     );
    SELECT COALESCE(array_agg(reason ORDER BY reason), ARRAY[]::text[])
      INTO assessment_reasons
      FROM jsonb_array_elements_text(NEW.reason_codes) AS reason;

    WITH requested AS (
        SELECT gate_id #>> '{}' AS id_text, ordinality
          FROM jsonb_array_elements(NEW.gate_result_ids)
               WITH ORDINALITY AS input(gate_id, ordinality)
    )
    SELECT COALESCE(
               jsonb_agg(to_jsonb(gate.content_hash) ORDER BY requested.ordinality),
               '[]'::jsonb
           )
      INTO gate_hashes
      FROM requested
      JOIN public.portfolio_liveproductpromotiongateresult AS gate
        ON gate.id::text = requested.id_text;

    WITH requested AS (
        SELECT gate_id #>> '{}' AS id_text, ordinality
          FROM jsonb_array_elements(NEW.gate_result_ids)
               WITH ORDINALITY AS input(gate_id, ordinality)
    )
    SELECT COALESCE(
               jsonb_agg(
                   jsonb_build_object(
                       'gate_code', gate.gate_code,
                       'outcome', gate.outcome,
                       'reason_codes', gate.reason_codes
                   ) ORDER BY requested.ordinality
               ),
               '[]'::jsonb
           )
      INTO actual_gate_values
      FROM requested
      JOIN public.portfolio_liveproductpromotiongateresult AS gate
        ON gate.id::text = requested.id_text;

    IF NEW.product_snapshot_id IS NOT NULL THEN
        SELECT public.growth_live_readiness_expected_full_gates(
                   product.catalog_source_document,
                   run_row.allowed_regions,
                   NEW.evaluated_at
               )
          INTO expected_gate_values
          FROM public.portfolio_liveproductsnapshot AS product
         WHERE product.id = NEW.product_snapshot_id;
    ELSE
        SELECT count(*), min(value::text)::jsonb
          INTO frozen_index_count, frozen_index
          FROM public.portfolio_liveportfoliosnapshot AS snapshot,
               LATERAL jsonb_array_elements(snapshot.product_index) AS value
         WHERE snapshot.id = NEW.portfolio_snapshot_id
           AND value->>'product_id' = NEW.catalog_product_id::text
           AND value->>'snapshot_id' = NEW.catalog_snapshot_id::text;
        IF frozen_index_count <> 1 OR frozen_index IS NULL THEN
            RAISE EXCEPTION USING ERRCODE = '23514',
                MESSAGE = 'frozen Catalog index input is absent or ambiguous';
        END IF;
        expected_gate_values :=
            public.growth_live_readiness_expected_index_failures(frozen_index);
    END IF;

    WITH requested AS (
        SELECT gate_id #>> '{}' AS id_text, ordinality AS gate_ordinality
          FROM jsonb_array_elements(NEW.gate_result_ids)
               WITH ORDINALITY AS input(gate_id, ordinality)
    ), expanded AS (
        SELECT requested.gate_ordinality,
               reason.ordinality AS reason_ordinality,
               reason.value AS reason_code
          FROM requested
          JOIN public.portfolio_liveproductpromotiongateresult AS gate
            ON gate.id::text = requested.id_text
          CROSS JOIN LATERAL jsonb_array_elements_text(gate.reason_codes)
                     WITH ORDINALITY AS reason(value, ordinality)
    ), first_occurrence AS (
        SELECT gate_ordinality, reason_ordinality, reason_code,
               row_number() OVER (
                   PARTITION BY reason_code
                   ORDER BY gate_ordinality, reason_ordinality
               ) AS duplicate_number
          FROM expanded
    )
    SELECT COALESCE(
               jsonb_agg(
                   to_jsonb(reason_code)
                   ORDER BY gate_ordinality, reason_ordinality
               ) FILTER (WHERE duplicate_number = 1),
               '[]'::jsonb
           )
      INTO expected_reason_codes
      FROM first_occurrence;

    expected_document := jsonb_build_object(
        'schema', 'live-readiness-assessment-v1',
        'assessment_kind', 'PRE_MANDATE',
        'run_id', NEW.readiness_run_id::text,
        'portfolio_snapshot_hash', portfolio_hash,
        'scope_hash', run_row.scope_hash,
        'catalog_product_id', NEW.catalog_product_id::text,
        'catalog_snapshot_id', NEW.catalog_snapshot_id::text,
        'catalog_snapshot_version', NEW.catalog_snapshot_version,
        'index_content_hash', NEW.index_content_hash,
        'product_snapshot_hash', product_hash,
        'assessment_version', NEW.assessment_version,
        'gate_hashes', gate_hashes,
        'status', NEW.status,
        'reason_codes', NEW.reason_codes,
        'rule_bundle', 'STRICT_V2',
        'evaluated_at', NEW.canonical_document->>'evaluated_at',
        'authorization_effect', 'NONE',
        'eligible_for_live_study', false
    );

    IF gate_count <> jsonb_array_length(NEW.gate_result_ids)
       OR NOT COALESCE(ordinals_valid, false)
       OR NOT COALESCE(all_lineage_valid, false)
       OR actual_gate_values IS DISTINCT FROM expected_gate_values
       OR gate_reasons <> assessment_reasons
       OR NEW.reason_codes IS DISTINCT FROM expected_reason_codes
       OR jsonb_typeof(NEW.canonical_document) IS DISTINCT FROM 'object'
       OR NEW.canonical_document IS DISTINCT FROM expected_document
       OR (NEW.canonical_document->>'evaluated_at')::timestamptz
          IS DISTINCT FROM NEW.evaluated_at
       OR public.growth_live_readiness_canonical_sha256(NEW.canonical_document)
          IS DISTINCT FROM NEW.content_hash
       OR (NEW.status = 'READY' AND (fail_count <> 0 OR unknown_count <> 0))
       OR (NEW.status = 'REVIEW_REQUIRED' AND (fail_count <> 0 OR unknown_count = 0))
       OR (NEW.status = 'NOT_READY' AND fail_count = 0)
       OR (NEW.status IN ('READY', 'REVIEW_REQUIRED') AND NEW.product_snapshot_id IS NULL)
       OR (
            NEW.product_snapshot_id IS NOT NULL
            AND (
                gate_count <> 11
                OR full_stage_count <> 11
                OR index_stage_count <> 0
                OR EXISTS (
                    WITH requested AS (
                        SELECT gate_id #>> '{}' AS id_text, ordinality
                          FROM jsonb_array_elements(NEW.gate_result_ids)
                               WITH ORDINALITY AS input(gate_id, ordinality)
                    )
                    SELECT 1
                      FROM requested
                      JOIN public.portfolio_liveproductpromotiongateresult AS gate
                        ON gate.id::text = requested.id_text
                     WHERE gate.gate_code <> (
                        ARRAY[
                            'PUBLICATION',
                            'MANDATE_SCOPE',
                            'APPROVED_CLAIMS',
                            'EVIDENCE_TRACEABILITY',
                            'APPLICATIONS',
                            'TECHNICAL_CONSTRAINTS',
                            'COMMERCIAL_CONSTRAINTS',
                            'CERTIFICATION_SCOPE',
                            'CAPACITY',
                            'PAGE_MEDIA',
                            'CTA'
                        ]::text[]
                     )[requested.ordinality]
                )
            )
       )
       OR (
            NEW.product_snapshot_id IS NULL
            AND (
                NEW.status <> 'NOT_READY'
                OR full_stage_count <> 0
                OR index_stage_count <> gate_count
                OR cardinality(assessment_reasons) = 0
                OR EXISTS (
                    WITH requested AS (
                        SELECT gate_id #>> '{}' AS id_text, ordinality
                          FROM jsonb_array_elements(NEW.gate_result_ids)
                               WITH ORDINALITY AS input(gate_id, ordinality)
                    ), positions AS (
                        SELECT requested.ordinality,
                               array_position(
                                   ARRAY[
                                       'PUBLICATION',
                                       'APPROVED_CLAIMS',
                                       'CAPACITY',
                                       'PAGE_MEDIA'
                                   ]::text[],
                                   gate.gate_code
                               ) AS code_position
                          FROM requested
                          JOIN public.portfolio_liveproductpromotiongateresult AS gate
                            ON gate.id::text = requested.id_text
                    ), ordered AS (
                        SELECT code_position,
                               lag(code_position) OVER (ORDER BY ordinality) AS previous_position
                          FROM positions
                    )
                    SELECT 1 FROM ordered
                     WHERE code_position IS NULL
                        OR code_position <= previous_position
                )
                OR EXISTS (
                    SELECT 1 FROM unnest(assessment_reasons) AS reason
                     WHERE reason NOT IN (
                        'PRODUCT_NOT_PUBLISHED',
                        'PRODUCT_ARCHIVED',
                        'NO_APPROVED_CLAIMS',
                        'CAPACITY_UNAVAILABLE',
                        'NO_PAGE_READY_MEDIA'
                     )
                )
            )
       ) THEN
        RAISE EXCEPTION USING ERRCODE = '23514',
            MESSAGE = 'LIVE promotion assessment status, gates, or reasons are inconsistent';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS growth_live_readiness_run_guard
    ON public.portfolio_livereadinessrun;
CREATE TRIGGER growth_live_readiness_run_guard
BEFORE INSERT OR UPDATE OR DELETE ON public.portfolio_livereadinessrun
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_live_readiness_run();

DROP TRIGGER IF EXISTS growth_live_portfolio_snapshot_guard
    ON public.portfolio_liveportfoliosnapshot;
CREATE TRIGGER growth_live_portfolio_snapshot_guard
BEFORE INSERT ON public.portfolio_liveportfoliosnapshot
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_live_portfolio_snapshot();
DROP TRIGGER IF EXISTS growth_live_portfolio_snapshot_immutable
    ON public.portfolio_liveportfoliosnapshot;
CREATE TRIGGER growth_live_portfolio_snapshot_immutable
BEFORE UPDATE OR DELETE ON public.portfolio_liveportfoliosnapshot
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_live_readiness_mutation();

DROP TRIGGER IF EXISTS growth_live_portfolio_item_guard
    ON public.portfolio_liveportfoliosnapshotitem;
CREATE TRIGGER growth_live_portfolio_item_guard
BEFORE INSERT ON public.portfolio_liveportfoliosnapshotitem
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_live_portfolio_snapshot_item();
DROP TRIGGER IF EXISTS growth_live_portfolio_item_immutable
    ON public.portfolio_liveportfoliosnapshotitem;
CREATE TRIGGER growth_live_portfolio_item_immutable
BEFORE UPDATE OR DELETE ON public.portfolio_liveportfoliosnapshotitem
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_live_readiness_mutation();

DROP TRIGGER IF EXISTS growth_live_product_snapshot_guard
    ON public.portfolio_liveproductsnapshot;
CREATE TRIGGER growth_live_product_snapshot_guard
BEFORE INSERT ON public.portfolio_liveproductsnapshot
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_live_product_snapshot();
DROP TRIGGER IF EXISTS growth_live_product_snapshot_immutable
    ON public.portfolio_liveproductsnapshot;
CREATE TRIGGER growth_live_product_snapshot_immutable
BEFORE UPDATE OR DELETE ON public.portfolio_liveproductsnapshot
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_live_readiness_mutation();

DROP TRIGGER IF EXISTS growth_live_product_gate_guard
    ON public.portfolio_liveproductpromotiongateresult;
CREATE TRIGGER growth_live_product_gate_guard
BEFORE INSERT ON public.portfolio_liveproductpromotiongateresult
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_live_product_gate();
DROP TRIGGER IF EXISTS growth_live_product_gate_immutable
    ON public.portfolio_liveproductpromotiongateresult;
CREATE TRIGGER growth_live_product_gate_immutable
BEFORE UPDATE OR DELETE ON public.portfolio_liveproductpromotiongateresult
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_live_readiness_mutation();

DROP TRIGGER IF EXISTS growth_live_product_assessment_guard
    ON public.portfolio_liveproductpromotionassessment;
CREATE TRIGGER growth_live_product_assessment_guard
BEFORE INSERT ON public.portfolio_liveproductpromotionassessment
FOR EACH ROW EXECUTE FUNCTION public.growth_enforce_live_product_assessment();
DROP TRIGGER IF EXISTS growth_live_product_assessment_immutable
    ON public.portfolio_liveproductpromotionassessment;
CREATE TRIGGER growth_live_product_assessment_immutable
BEFORE UPDATE OR DELETE ON public.portfolio_liveproductpromotionassessment
FOR EACH ROW EXECUTE FUNCTION public.growth_reject_live_readiness_mutation();
"""

REMOVE_TRIGGER_SQL = r"""
DROP TRIGGER IF EXISTS growth_live_product_assessment_immutable
    ON public.portfolio_liveproductpromotionassessment;
DROP TRIGGER IF EXISTS growth_live_product_assessment_guard
    ON public.portfolio_liveproductpromotionassessment;
DROP TRIGGER IF EXISTS growth_live_product_gate_immutable
    ON public.portfolio_liveproductpromotiongateresult;
DROP TRIGGER IF EXISTS growth_live_product_gate_guard
    ON public.portfolio_liveproductpromotiongateresult;
DROP TRIGGER IF EXISTS growth_live_product_snapshot_immutable
    ON public.portfolio_liveproductsnapshot;
DROP TRIGGER IF EXISTS growth_live_product_snapshot_guard
    ON public.portfolio_liveproductsnapshot;
DROP TRIGGER IF EXISTS growth_live_portfolio_item_immutable
    ON public.portfolio_liveportfoliosnapshotitem;
DROP TRIGGER IF EXISTS growth_live_portfolio_item_guard
    ON public.portfolio_liveportfoliosnapshotitem;
DROP TRIGGER IF EXISTS growth_live_portfolio_snapshot_immutable
    ON public.portfolio_liveportfoliosnapshot;
DROP TRIGGER IF EXISTS growth_live_portfolio_snapshot_guard
    ON public.portfolio_liveportfoliosnapshot;
DROP TRIGGER IF EXISTS growth_live_readiness_run_guard
    ON public.portfolio_livereadinessrun;
DROP FUNCTION IF EXISTS public.growth_enforce_live_product_assessment();
DROP FUNCTION IF EXISTS public.growth_enforce_live_product_gate();
DROP FUNCTION IF EXISTS public.growth_enforce_live_product_snapshot();
DROP FUNCTION IF EXISTS public.growth_enforce_live_portfolio_snapshot_item();
DROP FUNCTION IF EXISTS public.growth_enforce_live_portfolio_snapshot();
DROP FUNCTION IF EXISTS public.growth_enforce_live_readiness_run();
DROP FUNCTION IF EXISTS public.growth_reject_live_readiness_mutation();
DROP FUNCTION IF EXISTS public.growth_live_readiness_expected_full_gates(
    jsonb, jsonb, timestamptz
);
DROP FUNCTION IF EXISTS public.growth_live_readiness_expected_index_failures(jsonb);
DROP FUNCTION IF EXISTS public.growth_live_readiness_nonempty_object(jsonb);
DROP FUNCTION IF EXISTS public.growth_live_readiness_nonempty_text_array(jsonb);
DROP FUNCTION IF EXISTS public.growth_live_readiness_nonempty_text(jsonb);
DROP FUNCTION IF EXISTS public.growth_live_readiness_positive_number(jsonb);
DROP FUNCTION IF EXISTS public.growth_live_readiness_nonnegative_number(jsonb);
DROP FUNCTION IF EXISTS public.growth_live_readiness_parse_timestamptz(text);
DROP FUNCTION IF EXISTS public.growth_live_readiness_nonempty_plain_text(text);
DROP FUNCTION IF EXISTS public.growth_live_readiness_text_sha256(text);
DROP FUNCTION IF EXISTS public.growth_live_readiness_canonical_sha256(jsonb);
DROP FUNCTION IF EXISTS public.growth_live_readiness_canonical_jsonb(jsonb);
"""


def install_database_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        # SQLite remains the repository's application-service unit-test backend.
        # Production startup independently requires PostgreSQL; the database
        # defense layer is installed and acceptance-tested only there.
        return
    quote = schema_editor.connection.ops.quote_name
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(INSTALL_TRIGGER_SQL)
        cursor.execute(
            "SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)",
            [list(BLOCKED_WORKER_ROLES)],
        )
        available_roles = [row[0] for row in cursor.fetchall()]
        for table in READINESS_TABLES:
            table_sql = quote(table)
            policy_sql = quote(TENANT_POLICY)
            cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM PUBLIC")
            for role in available_roles:
                cursor.execute(f"REVOKE ALL PRIVILEGES ON TABLE {table_sql} FROM {quote(role)}")
            cursor.execute(f"ALTER TABLE {table_sql} ENABLE ROW LEVEL SECURITY")
            cursor.execute(f"DROP POLICY IF EXISTS {policy_sql} ON {table_sql}")
            tenant_condition = (
                "execution_mode = 'LIVE' AND NOT simulation "
                "AND authorization_effect = 'NONE' "
                "AND organization_id = CASE "
                "WHEN current_setting('showra.organization_id', true) ~ "
                "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' "
                "THEN current_setting('showra.organization_id', true)::uuid "
                "ELSE NULL::uuid END"
            )
            cursor.execute(
                f"CREATE POLICY {policy_sql} ON {table_sql} "
                f"USING ({tenant_condition}) WITH CHECK ({tenant_condition})"
            )


def remove_database_guards(apps, schema_editor):
    if schema_editor.connection.vendor != "postgresql":
        return
    quote = schema_editor.connection.ops.quote_name
    with schema_editor.connection.cursor() as cursor:
        for table in READINESS_TABLES:
            cursor.execute(f"DROP POLICY IF EXISTS {quote(TENANT_POLICY)} ON {quote(table)}")
            cursor.execute(f"ALTER TABLE {quote(table)} DISABLE ROW LEVEL SECURITY")
        cursor.execute(REMOVE_TRIGGER_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0002_add_operator_role"),
        ("portfolio", "0005_currentness_lease_and_guard_v2"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="LivePortfolioSnapshot",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "authorization_effect",
                    models.CharField(
                        choices=[("NONE", "No authorization effect")],
                        default="NONE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                (
                    "catalog_cursor",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("completed_event_cursor", models.PositiveBigIntegerField()),
                ("observed_high_water_cursor", models.PositiveBigIntegerField()),
                ("product_index", models.JSONField(default=list)),
                ("indexed_product_count", models.PositiveIntegerField()),
                ("evaluated_at", models.DateTimeField()),
                ("canonical_document", models.JSONField(default=dict)),
                (
                    "content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("source_versions", models.JSONField(default=dict)),
                (
                    "catalog_organization_link",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="live_portfolio_snapshots",
                        to="portfolio.catalogorganizationlink",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="LivePortfolioSnapshotItem",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "authorization_effect",
                    models.CharField(
                        choices=[("NONE", "No authorization effect")],
                        default="NONE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("ordinal", models.PositiveIntegerField()),
                ("catalog_product_id", models.UUIDField()),
                ("catalog_snapshot_id", models.UUIDField()),
                ("catalog_snapshot_version", models.PositiveBigIntegerField()),
                ("sequence", models.PositiveBigIntegerField()),
                ("product_name", models.CharField(max_length=255)),
                (
                    "model_number",
                    models.CharField(blank=True, max_length=255, null=True),
                ),
                ("category", models.CharField(blank=True, max_length=255, null=True)),
                (
                    "publication_status",
                    models.CharField(
                        choices=[
                            ("DRAFT", "Draft"),
                            ("PUBLISHED", "Published"),
                            ("PAUSED", "Paused"),
                            ("ARCHIVED", "Archived"),
                        ],
                        max_length=16,
                    ),
                ),
                ("claim_summary", models.JSONField(default=dict)),
                ("commercial_summary", models.JSONField(default=dict)),
                ("capacity_status", models.CharField(max_length=32)),
                ("certification_summary", models.JSONField(blank=True, default=list)),
                ("asset_summary", models.JSONField(default=dict)),
                (
                    "index_content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "portfolio_snapshot",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="items",
                        to="portfolio.liveportfoliosnapshot",
                    ),
                ),
                (
                    "source_read_model",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="live_snapshot_items",
                        to="portfolio.portfolioreadmodel",
                    ),
                ),
            ],
            options={
                "ordering": ("portfolio_snapshot", "ordinal"),
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="LiveProductSnapshot",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "authorization_effect",
                    models.CharField(
                        choices=[("NONE", "No authorization effect")],
                        default="NONE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("catalog_product_id", models.UUIDField()),
                ("catalog_snapshot_id", models.UUIDField()),
                ("catalog_snapshot_version", models.PositiveBigIntegerField()),
                ("sequence", models.PositiveBigIntegerField()),
                ("contract_version", models.CharField(default="1.0", max_length=32)),
                (
                    "publication_status",
                    models.CharField(
                        choices=[
                            ("DRAFT", "Draft"),
                            ("PUBLISHED", "Published"),
                            ("PAUSED", "Paused"),
                            ("ARCHIVED", "Archived"),
                        ],
                        max_length=16,
                    ),
                ),
                ("product_name", models.CharField(max_length=255)),
                (
                    "model_number",
                    models.CharField(blank=True, max_length=255, null=True),
                ),
                ("category", models.CharField(blank=True, max_length=255, null=True)),
                ("facts", models.JSONField(blank=True, default=list)),
                ("approved_claims", models.JSONField(blank=True, default=list)),
                ("applications", models.JSONField(blank=True, default=list)),
                ("technical_constraints", models.JSONField(blank=True, default=list)),
                ("commercial_constraints", models.JSONField(blank=True, default=dict)),
                ("capacity_snapshot", models.JSONField(blank=True, default=dict)),
                ("certification_snapshot", models.JSONField(blank=True, default=dict)),
                ("asset_summary", models.JSONField(blank=True, default=dict)),
                ("cta_capabilities", models.JSONField(blank=True, default=list)),
                ("evidence_refs", models.JSONField(blank=True, default=list)),
                ("catalog_source_document", models.JSONField(default=dict)),
                ("catalog_hash_canonical_json", models.TextField()),
                (
                    "catalog_content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("catalog_created_at", models.DateTimeField()),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "portfolio_snapshot",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="product_snapshots",
                        to="portfolio.liveportfoliosnapshot",
                    ),
                ),
                (
                    "portfolio_snapshot_item",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="product_snapshot",
                        to="portfolio.liveportfoliosnapshotitem",
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="LiveReadinessRun",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "authorization_effect",
                    models.CharField(
                        choices=[("NONE", "No authorization effect")],
                        default="NONE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("idempotency_key", models.CharField(max_length=128)),
                (
                    "request_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("requested_product_ids", models.JSONField(default=list)),
                ("allowed_regions", models.JSONField(default=list)),
                ("scope_document", models.JSONField(default=dict)),
                (
                    "scope_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("reservation_document", models.JSONField(blank=True, default=dict)),
                (
                    "reservation_hash",
                    models.CharField(
                        blank=True,
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("reservation_expires_at", models.DateTimeField(blank=True, null=True)),
                (
                    "rule_bundle_version",
                    models.CharField(default="STRICT_V2", max_length=64),
                ),
                (
                    "eligible_for_live_study",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "provider_access_allowed",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "customer_side_effects_allowed",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "source_fetch_allowed",
                    models.BooleanField(default=False, editable=False),
                ),
                (
                    "delivery_limit",
                    models.PositiveIntegerField(default=0, editable=False),
                ),
                (
                    "budget_limit",
                    models.DecimalField(decimal_places=4, default=0, editable=False, max_digits=18),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("RUNNING", "Running"),
                            ("COMPLETED", "Completed"),
                            ("STALE", "Stale"),
                            ("FAILED", "Failed"),
                        ],
                        default="RUNNING",
                        max_length=16,
                    ),
                ),
                ("attempt_generation", models.PositiveBigIntegerField(default=1)),
                (
                    "catalog_cursor",
                    models.CharField(
                        blank=True,
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("completed_event_cursor", models.PositiveBigIntegerField(default=0)),
                (
                    "observed_high_water_cursor",
                    models.PositiveBigIntegerField(default=0),
                ),
                ("evaluated_at", models.DateTimeField(blank=True, null=True)),
                (
                    "evaluation_transaction_id",
                    models.PositiveBigIntegerField(blank=True, editable=False, null=True),
                ),
                ("result_counts", models.JSONField(blank=True, default=dict)),
                ("last_error_code", models.CharField(blank=True, max_length=120)),
                ("started_at", models.DateTimeField()),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                (
                    "catalog_organization_link",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="live_readiness_runs",
                        to="portfolio.catalogorganizationlink",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "requested_by",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="requested_live_readiness_runs",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="LiveProductPromotionGateResult",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "authorization_effect",
                    models.CharField(
                        choices=[("NONE", "No authorization effect")],
                        default="NONE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("catalog_product_id", models.UUIDField()),
                ("catalog_snapshot_id", models.UUIDField()),
                ("catalog_snapshot_version", models.PositiveBigIntegerField()),
                (
                    "index_content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("assessment_version", models.PositiveBigIntegerField(default=1)),
                ("ordinal", models.PositiveIntegerField()),
                (
                    "stage",
                    models.CharField(
                        choices=[
                            ("INDEX", "Index"),
                            ("FULL_SNAPSHOT", "Full snapshot"),
                        ],
                        max_length=24,
                    ),
                ),
                ("gate_code", models.CharField(max_length=80)),
                (
                    "outcome",
                    models.CharField(
                        choices=[
                            ("PASS", "Pass"),
                            ("FAIL", "Fail"),
                            ("UNKNOWN", "Unknown"),
                        ],
                        max_length=16,
                    ),
                ),
                ("reason_codes", models.JSONField(blank=True, default=list)),
                ("evidence_refs", models.JSONField(blank=True, default=list)),
                ("rule_bundle_version", models.CharField(max_length=64)),
                ("evaluated_at", models.DateTimeField()),
                ("canonical_document", models.JSONField(default=dict)),
                (
                    "content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "portfolio_snapshot",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="gate_results",
                        to="portfolio.liveportfoliosnapshot",
                    ),
                ),
                (
                    "product_snapshot",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="promotion_gate_results",
                        to="portfolio.liveproductsnapshot",
                    ),
                ),
                (
                    "readiness_run",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="gate_results",
                        to="portfolio.livereadinessrun",
                    ),
                ),
            ],
            options={
                "ordering": (
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "assessment_version",
                    "ordinal",
                ),
                "abstract": False,
            },
        ),
        migrations.CreateModel(
            name="LiveProductPromotionAssessment",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "execution_mode",
                    models.CharField(
                        choices=[
                            ("DRY_RUN", "Dry run"),
                            ("SANDBOX", "Sandbox"),
                            ("LIVE", "Live"),
                        ],
                        default="LIVE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("simulation", models.BooleanField(default=False, editable=False)),
                (
                    "correlation_id",
                    models.UUIDField(default=uuid.uuid4, editable=False),
                ),
                (
                    "authorization_effect",
                    models.CharField(
                        choices=[("NONE", "No authorization effect")],
                        default="NONE",
                        editable=False,
                        max_length=16,
                    ),
                ),
                ("catalog_product_id", models.UUIDField()),
                ("catalog_snapshot_id", models.UUIDField()),
                ("catalog_snapshot_version", models.PositiveBigIntegerField()),
                (
                    "index_content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                ("assessment_version", models.PositiveBigIntegerField(default=1)),
                ("gate_result_ids", models.JSONField(default=list)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("READY", "Ready"),
                            ("NOT_READY", "Not ready"),
                            ("REVIEW_REQUIRED", "Review required"),
                        ],
                        max_length=24,
                    ),
                ),
                ("reason_codes", models.JSONField(blank=True, default=list)),
                ("evidence_refs", models.JSONField(blank=True, default=list)),
                ("rule_bundle_version", models.CharField(max_length=64)),
                ("evaluated_at", models.DateTimeField()),
                (
                    "eligible_for_live_study",
                    models.BooleanField(default=False, editable=False),
                ),
                ("canonical_document", models.JSONField(default=dict)),
                (
                    "content_hash",
                    models.CharField(
                        max_length=71,
                        validators=[
                            django.core.validators.RegexValidator(
                                message="Expected a canonical sha256:<64 lowercase hex> value.",
                                regex="^sha256:[0-9a-f]{64}$",
                            )
                        ],
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(app_label)s_%(class)s_records",
                        to="organizations.organization",
                    ),
                ),
                (
                    "portfolio_snapshot",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assessments",
                        to="portfolio.liveportfoliosnapshot",
                    ),
                ),
                (
                    "product_snapshot",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="promotion_assessments",
                        to="portfolio.liveproductsnapshot",
                    ),
                ),
                (
                    "readiness_run",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assessments",
                        to="portfolio.livereadinessrun",
                    ),
                ),
            ],
            options={
                "abstract": False,
            },
        ),
        migrations.AddField(
            model_name="liveportfoliosnapshot",
            name="readiness_run",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="portfolio_snapshot",
                to="portfolio.livereadinessrun",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveportfoliosnapshotitem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("authorization_effect", "NONE"),
                    ("execution_mode", "LIVE"),
                    ("simulation", False),
                ),
                name="portfolio_liveportfoliosnapshotitem_live_truth_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveportfoliosnapshotitem",
            constraint=models.UniqueConstraint(
                fields=("portfolio_snapshot", "ordinal"),
                name="pf_live_item_snap_ord_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveportfoliosnapshotitem",
            constraint=models.UniqueConstraint(
                fields=("portfolio_snapshot", "catalog_product_id"),
                name="pf_live_item_snap_prod_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveportfoliosnapshotitem",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("ordinal__gte", 1),
                    ("catalog_snapshot_version__gte", 1),
                    ("sequence__gte", 1),
                ),
                name="pf_live_item_versions_pos",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductsnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("authorization_effect", "NONE"),
                    ("execution_mode", "LIVE"),
                    ("simulation", False),
                ),
                name="portfolio_liveproductsnapshot_live_truth_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductsnapshot",
            constraint=models.UniqueConstraint(
                fields=("portfolio_snapshot", "catalog_snapshot_id"),
                name="pf_live_product_snap_ref_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductsnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(("catalog_snapshot_version__gte", 1), ("sequence__gte", 1)),
                name="pf_live_product_versions_pos",
            ),
        ),
        migrations.AddIndex(
            model_name="livereadinessrun",
            index=models.Index(
                fields=["organization", "status", "created_at"],
                name="pf_live_ready_org_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="livereadinessrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("authorization_effect", "NONE"),
                    ("execution_mode", "LIVE"),
                    ("simulation", False),
                ),
                name="portfolio_livereadinessrun_live_truth_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="livereadinessrun",
            constraint=models.UniqueConstraint(
                fields=("organization", "idempotency_key"),
                name="pf_live_ready_org_idem_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="livereadinessrun",
            constraint=models.CheckConstraint(
                condition=models.Q(("attempt_generation__gte", 1)),
                name="pf_live_ready_attempt_positive",
            ),
        ),
        migrations.AddConstraint(
            model_name="livereadinessrun",
            constraint=models.CheckConstraint(
                condition=models.Q(("status__in", ["RUNNING", "COMPLETED", "STALE", "FAILED"])),
                name="pf_live_ready_status_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="livereadinessrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("budget_limit", 0),
                    ("customer_side_effects_allowed", False),
                    ("delivery_limit", 0),
                    ("eligible_for_live_study", False),
                    ("provider_access_allowed", False),
                    ("source_fetch_allowed", False),
                ),
                name="pf_live_ready_no_side_effect",
            ),
        ),
        migrations.AddConstraint(
            model_name="livereadinessrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("completed_at__isnull", False),
                        ("evaluated_at__isnull", False),
                        ("status", "COMPLETED"),
                    ),
                    models.Q(
                        ("completed_at__isnull", True),
                        ("status__in", ["RUNNING", "STALE", "FAILED"]),
                    ),
                    _connector="OR",
                ),
                name="pf_live_ready_terminal_time",
            ),
        ),
        migrations.AddConstraint(
            model_name="livereadinessrun",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("evaluated_at__isnull", True),
                        ("evaluation_transaction_id__isnull", True),
                    ),
                    models.Q(
                        ("evaluated_at__isnull", False),
                        ("evaluation_transaction_id__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="pf_live_ready_eval_tx_coexist",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("authorization_effect", "NONE"),
                    ("execution_mode", "LIVE"),
                    ("simulation", False),
                ),
                name="portfolio_liveproductpromotiongateresult_live_truth_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.UniqueConstraint(
                fields=(
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "assessment_version",
                    "ordinal",
                ),
                name="pf_live_gate_input_ord_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.UniqueConstraint(
                fields=(
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "assessment_version",
                    "stage",
                    "gate_code",
                ),
                name="pf_live_gate_stage_code_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("catalog_snapshot_version__gte", 1),
                    ("assessment_version__gte", 1),
                    ("ordinal__gte", 1),
                ),
                name="pf_live_gate_versions_pos",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("stage", "INDEX"),
                    models.Q(("product_snapshot__isnull", False), ("stage", "FULL_SNAPSHOT")),
                    _connector="OR",
                ),
                name="pf_live_full_gate_snap_req",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.CheckConstraint(
                condition=models.Q(("stage__in", ["INDEX", "FULL_SNAPSHOT"])),
                name="pf_live_gate_stage_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.CheckConstraint(
                condition=models.Q(("outcome__in", ["PASS", "FAIL", "UNKNOWN"])),
                name="pf_live_gate_outcome_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotiongateresult",
            constraint=models.CheckConstraint(
                condition=models.Q(("rule_bundle_version", "STRICT_V2")),
                name="pf_live_gate_rule_strict_v2",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotionassessment",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("authorization_effect", "NONE"),
                    ("execution_mode", "LIVE"),
                    ("simulation", False),
                ),
                name="portfolio_liveproductpromotionassessment_live_truth_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotionassessment",
            constraint=models.UniqueConstraint(
                fields=(
                    "portfolio_snapshot",
                    "catalog_product_id",
                    "catalog_snapshot_id",
                    "catalog_snapshot_version",
                    "assessment_version",
                ),
                name="pf_live_assess_input_ver_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotionassessment",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("catalog_snapshot_version__gte", 1), ("assessment_version__gte", 1)
                ),
                name="pf_live_assess_versions_pos",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotionassessment",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("status", "NOT_READY"),
                    models.Q(
                        ("product_snapshot__isnull", False),
                        ("status__in", ["READY", "REVIEW_REQUIRED"]),
                    ),
                    _connector="OR",
                ),
                name="pf_live_assess_snap_req",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotionassessment",
            constraint=models.CheckConstraint(
                condition=models.Q(("eligible_for_live_study", False)),
                name="pf_live_assess_no_study",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotionassessment",
            constraint=models.CheckConstraint(
                condition=models.Q(("status__in", ["READY", "NOT_READY", "REVIEW_REQUIRED"])),
                name="pf_live_assess_status_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveproductpromotionassessment",
            constraint=models.CheckConstraint(
                condition=models.Q(("rule_bundle_version", "STRICT_V2")),
                name="pf_live_assess_rule_strict_v2",
            ),
        ),
        migrations.AddIndex(
            model_name="liveportfoliosnapshot",
            index=models.Index(fields=["organization", "created_at"], name="pf_live_snap_org_idx"),
        ),
        migrations.AddConstraint(
            model_name="liveportfoliosnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("authorization_effect", "NONE"),
                    ("execution_mode", "LIVE"),
                    ("simulation", False),
                ),
                name="portfolio_liveportfoliosnapshot_live_truth_only",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveportfoliosnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("indexed_product_count__gte", 1),
                    ("indexed_product_count__lte", 50),
                ),
                name="pf_live_snap_count_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="liveportfoliosnapshot",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("completed_event_cursor", models.F("observed_high_water_cursor"))
                ),
                name="pf_live_snap_cursor_drained",
            ),
        ),
        migrations.RunPython(
            install_database_guards,
            remove_database_guards,
        ),
    ]

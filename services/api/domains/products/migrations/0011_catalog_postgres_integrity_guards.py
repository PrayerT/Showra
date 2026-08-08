from django.db import migrations

FORWARD_SQL = r"""
CREATE OR REPLACE FUNCTION products_guard_catalog_snapshot_immutable()
RETURNS trigger
LANGUAGE plpgsql
AS $guard$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'CatalogProductSnapshot rows are append-only'
            USING ERRCODE = '23514';
    END IF;
    RAISE EXCEPTION 'CatalogProductSnapshot rows are immutable'
        USING ERRCODE = '23514';
END;
$guard$;

DROP TRIGGER IF EXISTS products_catalog_snapshot_immutable_guard
ON products_catalogproductsnapshot;
CREATE TRIGGER products_catalog_snapshot_immutable_guard
BEFORE UPDATE OR DELETE ON products_catalogproductsnapshot
FOR EACH ROW EXECUTE FUNCTION products_guard_catalog_snapshot_immutable();


CREATE OR REPLACE FUNCTION products_guard_catalog_snapshot_head()
RETURNS trigger
LANGUAGE plpgsql
AS $guard$
DECLARE
    snapshot_organization_id uuid;
    snapshot_product_id uuid;
    snapshot_version_value bigint;
    snapshot_sequence_value bigint;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'CatalogProductSnapshotHead rows cannot be deleted'
            USING ERRCODE = '23514';
    END IF;

    SELECT organization_id, product_id, snapshot_version, product_sequence
      INTO snapshot_organization_id,
           snapshot_product_id,
           snapshot_version_value,
           snapshot_sequence_value
      FROM products_catalogproductsnapshot
     WHERE id = NEW.snapshot_id;
    IF NOT FOUND
       OR snapshot_organization_id IS DISTINCT FROM NEW.organization_id
       OR snapshot_product_id IS DISTINCT FROM NEW.product_id
       OR snapshot_version_value IS DISTINCT FROM NEW.snapshot_version
       OR snapshot_sequence_value IS DISTINCT FROM NEW.product_sequence THEN
        RAISE EXCEPTION 'CatalogProductSnapshotHead must exactly describe its snapshot'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'INSERT' THEN
        IF NEW.snapshot_version < 1
           OR NEW.product_sequence < 1
           OR NEW.portfolio_revision < 1 THEN
            RAISE EXCEPTION 'CatalogProductSnapshotHead counters must be positive'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.id IS DISTINCT FROM NEW.id
       OR OLD.organization_id IS DISTINCT FROM NEW.organization_id
       OR OLD.product_id IS DISTINCT FROM NEW.product_id
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'CatalogProductSnapshotHead identity is immutable'
            USING ERRCODE = '23514';
    END IF;

    IF OLD.snapshot_id IS DISTINCT FROM NEW.snapshot_id THEN
        IF NEW.snapshot_version IS DISTINCT FROM OLD.snapshot_version + 1
           OR NEW.product_sequence IS DISTINCT FROM OLD.product_sequence + 1
           OR NEW.portfolio_revision <= OLD.portfolio_revision THEN
            RAISE EXCEPTION 'CatalogProductSnapshotHead may only advance monotonically'
                USING ERRCODE = '23514';
        END IF;
    ELSIF OLD.snapshot_version IS DISTINCT FROM NEW.snapshot_version
       OR OLD.product_sequence IS DISTINCT FROM NEW.product_sequence
       OR OLD.portfolio_revision IS DISTINCT FROM NEW.portfolio_revision THEN
        RAISE EXCEPTION 'CatalogProductSnapshotHead counters cannot change without a new snapshot'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$guard$;

DROP TRIGGER IF EXISTS products_catalog_snapshot_head_guard
ON products_catalogproductsnapshothead;
CREATE TRIGGER products_catalog_snapshot_head_guard
BEFORE INSERT OR UPDATE OR DELETE ON products_catalogproductsnapshothead
FOR EACH ROW EXECUTE FUNCTION products_guard_catalog_snapshot_head();


CREATE OR REPLACE FUNCTION products_guard_catalog_event_outbox()
RETURNS trigger
LANGUAGE plpgsql
AS $guard$
DECLARE
    snapshot_organization_id uuid;
    snapshot_product_id uuid;
    snapshot_version_value bigint;
    snapshot_sequence_value bigint;
    snapshot_content_hash text;
    snapshot_publication_status text;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'CatalogProductEventOutbox rows are append-only'
            USING ERRCODE = '23514';
    END IF;

    IF TG_OP = 'INSERT' THEN
        SELECT organization_id,
               product_id,
               snapshot_version,
               product_sequence,
               content_hash,
               publication_status
          INTO snapshot_organization_id,
               snapshot_product_id,
               snapshot_version_value,
               snapshot_sequence_value,
               snapshot_content_hash,
               snapshot_publication_status
          FROM products_catalogproductsnapshot
         WHERE id = NEW.snapshot_id;
        IF NOT FOUND
           OR snapshot_organization_id IS DISTINCT FROM NEW.organization_id
           OR snapshot_product_id IS DISTINCT FROM NEW.product_id
           OR snapshot_version_value IS DISTINCT FROM NEW.snapshot_version
           OR snapshot_sequence_value IS DISTINCT FROM NEW.product_sequence
           OR NEW.payload->>'snapshot_id' IS DISTINCT FROM NEW.snapshot_id::text
           OR NEW.payload->>'content_hash' IS DISTINCT FROM 'sha256:' || snapshot_content_hash
           OR NEW.payload->>'publication_status'
                IS DISTINCT FROM snapshot_publication_status THEN
            RAISE EXCEPTION 'CatalogProductEventOutbox lineage must match its snapshot'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.id IS DISTINCT FROM NEW.id
       OR OLD.organization_id IS DISTINCT FROM NEW.organization_id
       OR OLD.contract_version IS DISTINCT FROM NEW.contract_version
       OR OLD.event_type IS DISTINCT FROM NEW.event_type
       OR OLD.product_id IS DISTINCT FROM NEW.product_id
       OR OLD.snapshot_id IS DISTINCT FROM NEW.snapshot_id
       OR OLD.snapshot_version IS DISTINCT FROM NEW.snapshot_version
       OR OLD.product_sequence IS DISTINCT FROM NEW.product_sequence
       OR OLD.portfolio_revision IS DISTINCT FROM NEW.portfolio_revision
       OR OLD.changed_fields IS DISTINCT FROM NEW.changed_fields
       OR OLD.payload IS DISTINCT FROM NEW.payload
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'CatalogProductEventOutbox event lineage is immutable'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.attempt_count < OLD.attempt_count THEN
        RAISE EXCEPTION 'CatalogProductEventOutbox attempt_count cannot decrease'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.delivered_at IS NOT NULL
       AND OLD.delivered_at IS DISTINCT FROM NEW.delivered_at THEN
        RAISE EXCEPTION 'CatalogProductEventOutbox delivered_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.status = 'DELIVERED' AND NEW.status <> 'DELIVERED' THEN
        RAISE EXCEPTION 'Delivered CatalogProductEventOutbox rows cannot be reopened'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.status NOT IN ('PENDING', 'DELIVERED', 'FAILED') THEN
        RAISE EXCEPTION 'CatalogProductEventOutbox status is invalid'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.status = 'DELIVERED' AND NEW.delivered_at IS NULL THEN
        RAISE EXCEPTION 'Delivered CatalogProductEventOutbox rows require delivered_at'
            USING ERRCODE = '23514';
    END IF;
    IF NEW.status <> 'DELIVERED' AND NEW.delivered_at IS NOT NULL THEN
        RAISE EXCEPTION 'Only delivered CatalogProductEventOutbox rows may set delivered_at'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$guard$;

DROP TRIGGER IF EXISTS products_catalog_event_outbox_guard
ON products_catalogproducteventoutbox;
CREATE TRIGGER products_catalog_event_outbox_guard
BEFORE INSERT OR UPDATE OR DELETE ON products_catalogproducteventoutbox
FOR EACH ROW EXECUTE FUNCTION products_guard_catalog_event_outbox();


CREATE OR REPLACE FUNCTION products_guard_promotion_profile_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $guard$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'ProductPromotionProfile rows are append-only'
            USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'AI_DRAFT' THEN
            RAISE EXCEPTION 'ProductPromotionProfile must start as AI_DRAFT'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.id IS DISTINCT FROM NEW.id
       OR OLD.organization_id IS DISTINCT FROM NEW.organization_id
       OR OLD.product_id IS DISTINCT FROM NEW.product_id
       OR OLD.version IS DISTINCT FROM NEW.version
       OR OLD.supersedes_id IS DISTINCT FROM NEW.supersedes_id
       OR OLD.source_catalog_snapshot_id IS DISTINCT FROM NEW.source_catalog_snapshot_id
       OR OLD.source_truth_hash IS DISTINCT FROM NEW.source_truth_hash
       OR OLD.schema_version IS DISTINCT FROM NEW.schema_version
       OR OLD.draft_document IS DISTINCT FROM NEW.draft_document
       OR OLD.draft_hash IS DISTINCT FROM NEW.draft_hash
       OR OLD.generation_job_id IS DISTINCT FROM NEW.generation_job_id
       OR OLD.model_run_id IS DISTINCT FROM NEW.model_run_id
       OR OLD.prompt_version IS DISTINCT FROM NEW.prompt_version
       OR OLD.idempotency_key IS DISTINCT FROM NEW.idempotency_key
       OR OLD.created_by_id IS DISTINCT FROM NEW.created_by_id
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'ProductPromotionProfile draft lineage is immutable'
            USING ERRCODE = '23514';
    END IF;

    IF OLD.status IS DISTINCT FROM NEW.status AND NOT (
        (OLD.status = 'AI_DRAFT' AND NEW.status = 'PENDING_CONFIRMATION')
        OR (OLD.status = 'PENDING_CONFIRMATION' AND NEW.status IN ('CONFIRMED', 'REJECTED'))
        OR (OLD.status = 'CONFIRMED' AND NEW.status = 'PUBLISHED')
        OR (
            OLD.status = 'PUBLISHED'
            AND NEW.status IN ('SUPERSEDED', 'WITHDRAWN', 'STALE')
        )
    ) THEN
        RAISE EXCEPTION 'Illegal ProductPromotionProfile status transition: % -> %',
            OLD.status, NEW.status
            USING ERRCODE = '23514';
    END IF;

    IF OLD.submitted_at IS NOT NULL
       AND OLD.submitted_at IS DISTINCT FROM NEW.submitted_at THEN
        RAISE EXCEPTION 'ProductPromotionProfile submitted_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.confirmed_document IS NOT NULL
       AND OLD.confirmed_document IS DISTINCT FROM NEW.confirmed_document THEN
        RAISE EXCEPTION 'ProductPromotionProfile confirmed_document is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.confirmed_hash <> ''
       AND OLD.confirmed_hash IS DISTINCT FROM NEW.confirmed_hash THEN
        RAISE EXCEPTION 'ProductPromotionProfile confirmed_hash is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.confirmed_by_id IS NOT NULL
       AND OLD.confirmed_by_id IS DISTINCT FROM NEW.confirmed_by_id THEN
        RAISE EXCEPTION 'ProductPromotionProfile confirmed_by is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.confirmed_at IS NOT NULL
       AND OLD.confirmed_at IS DISTINCT FROM NEW.confirmed_at THEN
        RAISE EXCEPTION 'ProductPromotionProfile confirmed_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.published_by_id IS NOT NULL
       AND OLD.published_by_id IS DISTINCT FROM NEW.published_by_id THEN
        RAISE EXCEPTION 'ProductPromotionProfile published_by is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.published_at IS NOT NULL
       AND OLD.published_at IS DISTINCT FROM NEW.published_at THEN
        RAISE EXCEPTION 'ProductPromotionProfile published_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.published_catalog_snapshot_id IS NOT NULL
       AND OLD.published_catalog_snapshot_id
            IS DISTINCT FROM NEW.published_catalog_snapshot_id THEN
        RAISE EXCEPTION 'Published ProductSnapshot reference is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.published_catalog_snapshot_id IS NULL
       AND NEW.published_catalog_snapshot_id IS NOT NULL
       AND NOT (OLD.status = 'PUBLISHED' AND NEW.status = 'PUBLISHED') THEN
        RAISE EXCEPTION 'Published ProductSnapshot may only be attached after publication'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.withdrawn_by_id IS NOT NULL
       AND OLD.withdrawn_by_id IS DISTINCT FROM NEW.withdrawn_by_id THEN
        RAISE EXCEPTION 'ProductPromotionProfile withdrawn_by is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.withdrawn_at IS NOT NULL
       AND OLD.withdrawn_at IS DISTINCT FROM NEW.withdrawn_at THEN
        RAISE EXCEPTION 'ProductPromotionProfile withdrawn_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF (
        OLD.terminal_reason <> ''
        OR OLD.status IN ('REJECTED', 'SUPERSEDED', 'WITHDRAWN', 'STALE')
       )
       AND OLD.terminal_reason IS DISTINCT FROM NEW.terminal_reason THEN
        RAISE EXCEPTION 'ProductPromotionProfile terminal_reason is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$guard$;

DROP TRIGGER IF EXISTS products_promotion_profile_guard
ON products_productpromotionprofile;
CREATE TRIGGER products_promotion_profile_guard
BEFORE INSERT OR UPDATE OR DELETE ON products_productpromotionprofile
FOR EACH ROW EXECUTE FUNCTION products_guard_promotion_profile_mutation();


CREATE OR REPLACE FUNCTION products_guard_outbound_claim_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $guard$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'OutboundClaim rows are append-only'
            USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'AI_DRAFT' THEN
            RAISE EXCEPTION 'OutboundClaim must start as AI_DRAFT'
                USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.id IS DISTINCT FROM NEW.id
       OR OLD.organization_id IS DISTINCT FROM NEW.organization_id
       OR OLD.profile_id IS DISTINCT FROM NEW.profile_id
       OR OLD.ordinal IS DISTINCT FROM NEW.ordinal
       OR OLD.claim_key IS DISTINCT FROM NEW.claim_key
       OR OLD.claim_type IS DISTINCT FROM NEW.claim_type
       OR OLD.language IS DISTINCT FROM NEW.language
       OR OLD.draft_text IS DISTINCT FROM NEW.draft_text
       OR OLD.draft_hash IS DISTINCT FROM NEW.draft_hash
       OR OLD.evidence_refs IS DISTINCT FROM NEW.evidence_refs
       OR OLD.approval_scope IS DISTINCT FROM NEW.approval_scope
       OR OLD.model_run_id IS DISTINCT FROM NEW.model_run_id
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'OutboundClaim draft and evidence lineage is immutable'
            USING ERRCODE = '23514';
    END IF;

    IF OLD.status IS DISTINCT FROM NEW.status AND NOT (
        (OLD.status = 'AI_DRAFT' AND NEW.status IN ('CONFIRMED', 'REJECTED'))
        OR (OLD.status = 'CONFIRMED' AND NEW.status = 'PUBLISHED')
        OR (
            OLD.status = 'PUBLISHED'
            AND NEW.status IN ('SUPERSEDED', 'WITHDRAWN', 'STALE')
        )
    ) THEN
        RAISE EXCEPTION 'Illegal OutboundClaim status transition: % -> %',
            OLD.status, NEW.status
            USING ERRCODE = '23514';
    END IF;

    IF OLD.confirmed_text <> ''
       AND OLD.confirmed_text IS DISTINCT FROM NEW.confirmed_text THEN
        RAISE EXCEPTION 'OutboundClaim confirmed_text is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.confirmed_hash <> ''
       AND OLD.confirmed_hash IS DISTINCT FROM NEW.confirmed_hash THEN
        RAISE EXCEPTION 'OutboundClaim confirmed_hash is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.confirmed_by_id IS NOT NULL
       AND OLD.confirmed_by_id IS DISTINCT FROM NEW.confirmed_by_id THEN
        RAISE EXCEPTION 'OutboundClaim confirmed_by is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.confirmed_at IS NOT NULL
       AND OLD.confirmed_at IS DISTINCT FROM NEW.confirmed_at THEN
        RAISE EXCEPTION 'OutboundClaim confirmed_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.rejected_by_id IS NOT NULL
       AND OLD.rejected_by_id IS DISTINCT FROM NEW.rejected_by_id THEN
        RAISE EXCEPTION 'OutboundClaim rejected_by is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.rejected_at IS NOT NULL
       AND OLD.rejected_at IS DISTINCT FROM NEW.rejected_at THEN
        RAISE EXCEPTION 'OutboundClaim rejected_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF (OLD.rejection_reason <> '' OR OLD.status = 'REJECTED')
       AND OLD.rejection_reason IS DISTINCT FROM NEW.rejection_reason THEN
        RAISE EXCEPTION 'OutboundClaim rejection_reason is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    IF OLD.published_at IS NOT NULL
       AND OLD.published_at IS DISTINCT FROM NEW.published_at THEN
        RAISE EXCEPTION 'OutboundClaim published_at is immutable once set'
            USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$guard$;

DROP TRIGGER IF EXISTS products_outbound_claim_guard
ON products_outboundclaim;
CREATE TRIGGER products_outbound_claim_guard
BEFORE INSERT OR UPDATE OR DELETE ON products_outboundclaim
FOR EACH ROW EXECUTE FUNCTION products_guard_outbound_claim_mutation();


CREATE OR REPLACE FUNCTION products_validate_promotion_profile_final()
RETURNS trigger
LANGUAGE plpgsql
AS $validate$
DECLARE
    profile_row products_productpromotionprofile%ROWTYPE;
    source_snapshot_version bigint;
    claim_count bigint;
    eligible_claim_count bigint;
    invalid_claim_count bigint;
BEGIN
    SELECT * INTO profile_row
      FROM products_productpromotionprofile
     WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    SELECT snapshot_version INTO source_snapshot_version
     FROM products_catalogproductsnapshot
     WHERE id = profile_row.source_catalog_snapshot_id
       AND organization_id = profile_row.organization_id
       AND product_id = profile_row.product_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ProductPromotionProfile source snapshot lineage is invalid'
            USING ERRCODE = '23514';
    END IF;

    IF profile_row.draft_document IS NULL
       OR jsonb_typeof(profile_row.draft_document) <> 'object'
       OR profile_row.draft_hash = '' THEN
        RAISE EXCEPTION 'ProductPromotionProfile draft fields are required'
            USING ERRCODE = '23514';
    END IF;

    IF profile_row.status IN ('AI_DRAFT', 'PENDING_CONFIRMATION', 'REJECTED') THEN
        IF profile_row.confirmed_document IS NOT NULL
           OR profile_row.confirmed_hash <> ''
           OR profile_row.confirmed_by_id IS NOT NULL
           OR profile_row.confirmed_at IS NOT NULL
           OR profile_row.published_by_id IS NOT NULL
           OR profile_row.published_at IS NOT NULL
           OR profile_row.published_catalog_snapshot_id IS NOT NULL
           OR profile_row.withdrawn_by_id IS NOT NULL
           OR profile_row.withdrawn_at IS NOT NULL THEN
            RAISE EXCEPTION 'ProductPromotionProfile audit fields do not match its stage'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF profile_row.status = 'AI_DRAFT' AND profile_row.submitted_at IS NOT NULL THEN
        RAISE EXCEPTION 'AI_DRAFT ProductPromotionProfile cannot be submitted already'
            USING ERRCODE = '23514';
    END IF;
    IF profile_row.status = 'AI_DRAFT' AND profile_row.terminal_reason <> '' THEN
        RAISE EXCEPTION 'AI_DRAFT ProductPromotionProfile cannot have a terminal reason'
            USING ERRCODE = '23514';
    END IF;
    IF profile_row.status = 'PENDING_CONFIRMATION' THEN
        IF profile_row.submitted_at IS NULL OR profile_row.terminal_reason <> '' THEN
            RAISE EXCEPTION 'PENDING_CONFIRMATION requires submitted_at only'
                USING ERRCODE = '23514';
        END IF;
        SELECT count(*),
               count(*) FILTER (WHERE status = 'AI_DRAFT'),
               count(*) FILTER (WHERE status <> 'AI_DRAFT')
          INTO claim_count, eligible_claim_count, invalid_claim_count
          FROM products_outboundclaim
         WHERE profile_id = profile_row.id;
        IF claim_count < 1 OR invalid_claim_count > 0 THEN
            RAISE EXCEPTION 'PENDING_CONFIRMATION requires AI_DRAFT claims'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF profile_row.status = 'REJECTED' THEN
        IF profile_row.submitted_at IS NULL OR profile_row.terminal_reason = '' THEN
            RAISE EXCEPTION 'REJECTED ProductPromotionProfile requires submission and reason'
                USING ERRCODE = '23514';
        END IF;
    END IF;

    IF profile_row.status IN (
        'CONFIRMED', 'PUBLISHED', 'SUPERSEDED', 'WITHDRAWN', 'STALE'
    ) THEN
        IF profile_row.submitted_at IS NULL
           OR profile_row.confirmed_document IS NULL
           OR jsonb_typeof(profile_row.confirmed_document) <> 'object'
           OR profile_row.confirmed_hash = ''
           OR profile_row.confirmed_by_id IS NULL
           OR profile_row.confirmed_at IS NULL THEN
            RAISE EXCEPTION 'Confirmed ProductPromotionProfile stages require confirmation audit'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF profile_row.status = 'CONFIRMED' THEN
        IF profile_row.published_by_id IS NOT NULL
           OR profile_row.published_at IS NOT NULL
           OR profile_row.published_catalog_snapshot_id IS NOT NULL
           OR profile_row.withdrawn_by_id IS NOT NULL
           OR profile_row.withdrawn_at IS NOT NULL
           OR profile_row.terminal_reason <> '' THEN
            RAISE EXCEPTION 'CONFIRMED ProductPromotionProfile cannot contain publication audit'
                USING ERRCODE = '23514';
        END IF;
        SELECT count(*),
               count(*) FILTER (WHERE status = 'CONFIRMED'),
               count(*) FILTER (WHERE status NOT IN ('CONFIRMED', 'REJECTED'))
          INTO claim_count, eligible_claim_count, invalid_claim_count
          FROM products_outboundclaim
         WHERE profile_id = profile_row.id;
        IF claim_count < 1 OR eligible_claim_count < 1 OR invalid_claim_count > 0 THEN
            RAISE EXCEPTION 'CONFIRMED profile requires confirmed or rejected claims'
                USING ERRCODE = '23514';
        END IF;
    END IF;

    IF profile_row.status IN ('PUBLISHED', 'SUPERSEDED', 'WITHDRAWN', 'STALE') THEN
        IF profile_row.published_by_id IS NULL
           OR profile_row.published_at IS NULL
           OR profile_row.published_catalog_snapshot_id IS NULL THEN
            RAISE EXCEPTION 'Published ProductPromotionProfile stages require publication audit'
                USING ERRCODE = '23514';
        END IF;
        PERFORM 1
          FROM products_catalogproductsnapshot
         WHERE id = profile_row.published_catalog_snapshot_id
           AND organization_id = profile_row.organization_id
           AND product_id = profile_row.product_id
           AND publication_status = 'PUBLISHED'
           AND snapshot_version > source_snapshot_version;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Published ProductPromotionProfile snapshot lineage is invalid'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF profile_row.status = 'PUBLISHED' THEN
        IF profile_row.withdrawn_by_id IS NOT NULL
           OR profile_row.withdrawn_at IS NOT NULL
           OR profile_row.terminal_reason <> '' THEN
            RAISE EXCEPTION 'PUBLISHED ProductPromotionProfile cannot contain terminal audit'
                USING ERRCODE = '23514';
        END IF;
        SELECT count(*),
               count(*) FILTER (WHERE status = 'PUBLISHED'),
               count(*) FILTER (WHERE status NOT IN ('PUBLISHED', 'REJECTED'))
          INTO claim_count, eligible_claim_count, invalid_claim_count
          FROM products_outboundclaim
         WHERE profile_id = profile_row.id;
        IF claim_count < 1 OR eligible_claim_count < 1 OR invalid_claim_count > 0 THEN
            RAISE EXCEPTION 'PUBLISHED profile requires published or rejected claims'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF profile_row.status = 'SUPERSEDED' THEN
        IF profile_row.terminal_reason = ''
           OR profile_row.withdrawn_by_id IS NOT NULL
           OR profile_row.withdrawn_at IS NOT NULL THEN
            RAISE EXCEPTION 'SUPERSEDED ProductPromotionProfile requires terminal audit'
                USING ERRCODE = '23514';
        END IF;
        SELECT count(*),
               count(*) FILTER (WHERE status = 'SUPERSEDED'),
               count(*) FILTER (WHERE status NOT IN ('SUPERSEDED', 'REJECTED'))
          INTO claim_count, eligible_claim_count, invalid_claim_count
          FROM products_outboundclaim
         WHERE profile_id = profile_row.id;
        IF eligible_claim_count < 1 OR invalid_claim_count > 0 THEN
            RAISE EXCEPTION 'SUPERSEDED profile requires superseded or rejected claims'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF profile_row.status = 'WITHDRAWN' THEN
        IF profile_row.withdrawn_by_id IS NULL OR profile_row.withdrawn_at IS NULL THEN
            RAISE EXCEPTION 'WITHDRAWN ProductPromotionProfile requires withdrawal audit'
                USING ERRCODE = '23514';
        END IF;
        SELECT count(*),
               count(*) FILTER (WHERE status = 'WITHDRAWN'),
               count(*) FILTER (WHERE status NOT IN ('WITHDRAWN', 'REJECTED'))
          INTO claim_count, eligible_claim_count, invalid_claim_count
          FROM products_outboundclaim
         WHERE profile_id = profile_row.id;
        IF eligible_claim_count < 1 OR invalid_claim_count > 0 THEN
            RAISE EXCEPTION 'WITHDRAWN profile requires withdrawn or rejected claims'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF profile_row.status = 'STALE' THEN
        IF profile_row.terminal_reason = '' THEN
            RAISE EXCEPTION 'STALE ProductPromotionProfile requires a terminal reason'
                USING ERRCODE = '23514';
        END IF;
        SELECT count(*),
               count(*) FILTER (WHERE status = 'STALE'),
               count(*) FILTER (WHERE status NOT IN ('STALE', 'REJECTED'))
          INTO claim_count, eligible_claim_count, invalid_claim_count
          FROM products_outboundclaim
         WHERE profile_id = profile_row.id;
        IF eligible_claim_count < 1 OR invalid_claim_count > 0 THEN
            RAISE EXCEPTION 'STALE profile requires stale or rejected claims'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NULL;
END;
$validate$;

DROP TRIGGER IF EXISTS products_promotion_profile_final_guard
ON products_productpromotionprofile;
CREATE CONSTRAINT TRIGGER products_promotion_profile_final_guard
AFTER INSERT OR UPDATE ON products_productpromotionprofile
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION products_validate_promotion_profile_final();


CREATE OR REPLACE FUNCTION products_validate_outbound_claim_final()
RETURNS trigger
LANGUAGE plpgsql
AS $validate$
DECLARE
    claim_row products_outboundclaim%ROWTYPE;
    profile_status_value text;
BEGIN
    SELECT * INTO claim_row
      FROM products_outboundclaim
     WHERE id = NEW.id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    SELECT status INTO profile_status_value
      FROM products_productpromotionprofile
     WHERE id = claim_row.profile_id
       AND organization_id = claim_row.organization_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'OutboundClaim profile lineage is invalid'
            USING ERRCODE = '23514';
    END IF;
    IF claim_row.approval_scope <> 'OUTBOUND'
       OR btrim(claim_row.draft_text) = ''
       OR claim_row.draft_hash = ''
       OR jsonb_typeof(claim_row.evidence_refs) <> 'array' THEN
        RAISE EXCEPTION 'OutboundClaim draft fields are invalid'
            USING ERRCODE = '23514';
    END IF;

    IF claim_row.status = 'AI_DRAFT' THEN
        IF claim_row.confirmed_text <> ''
           OR claim_row.confirmed_hash <> ''
           OR claim_row.confirmed_by_id IS NOT NULL
           OR claim_row.confirmed_at IS NOT NULL
           OR claim_row.rejected_by_id IS NOT NULL
           OR claim_row.rejected_at IS NOT NULL
           OR claim_row.rejection_reason <> ''
           OR claim_row.published_at IS NOT NULL
           OR profile_status_value NOT IN ('AI_DRAFT', 'PENDING_CONFIRMATION') THEN
            RAISE EXCEPTION 'AI_DRAFT OutboundClaim audit or profile stage is invalid'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF claim_row.status IN ('CONFIRMED', 'PUBLISHED', 'SUPERSEDED', 'WITHDRAWN', 'STALE') THEN
        IF btrim(claim_row.confirmed_text) = ''
           OR claim_row.confirmed_hash = ''
           OR jsonb_array_length(claim_row.evidence_refs) < 1
           OR claim_row.confirmed_by_id IS NULL
           OR claim_row.confirmed_at IS NULL
           OR claim_row.rejected_by_id IS NOT NULL
           OR claim_row.rejected_at IS NOT NULL
           OR claim_row.rejection_reason <> '' THEN
            RAISE EXCEPTION 'Confirmed OutboundClaim stages require confirmation audit'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF claim_row.status = 'CONFIRMED' THEN
        IF claim_row.published_at IS NOT NULL OR profile_status_value <> 'CONFIRMED' THEN
            RAISE EXCEPTION 'CONFIRMED OutboundClaim profile stage is invalid'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF claim_row.status = 'REJECTED' THEN
        IF claim_row.confirmed_text <> ''
           OR claim_row.confirmed_hash <> ''
           OR claim_row.confirmed_by_id IS NOT NULL
           OR claim_row.confirmed_at IS NOT NULL
           OR claim_row.rejected_by_id IS NULL
           OR claim_row.rejected_at IS NULL
           OR claim_row.published_at IS NOT NULL
           OR profile_status_value NOT IN (
                'REJECTED', 'CONFIRMED', 'PUBLISHED', 'SUPERSEDED', 'WITHDRAWN', 'STALE'
           ) THEN
            RAISE EXCEPTION 'REJECTED OutboundClaim audit or profile stage is invalid'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF claim_row.status IN ('PUBLISHED', 'SUPERSEDED', 'WITHDRAWN', 'STALE') THEN
        IF claim_row.published_at IS NULL THEN
            RAISE EXCEPTION 'Published OutboundClaim stages require published_at'
                USING ERRCODE = '23514';
        END IF;
    END IF;
    IF claim_row.status = 'PUBLISHED' AND profile_status_value <> 'PUBLISHED' THEN
        RAISE EXCEPTION 'PUBLISHED OutboundClaim requires a PUBLISHED profile'
            USING ERRCODE = '23514';
    END IF;
    IF claim_row.status = 'SUPERSEDED' AND profile_status_value <> 'SUPERSEDED' THEN
        RAISE EXCEPTION 'SUPERSEDED OutboundClaim requires a SUPERSEDED profile'
            USING ERRCODE = '23514';
    END IF;
    IF claim_row.status = 'WITHDRAWN' AND profile_status_value <> 'WITHDRAWN' THEN
        RAISE EXCEPTION 'WITHDRAWN OutboundClaim requires a WITHDRAWN profile'
            USING ERRCODE = '23514';
    END IF;
    IF claim_row.status = 'STALE' AND profile_status_value <> 'STALE' THEN
        RAISE EXCEPTION 'STALE OutboundClaim requires a STALE profile'
            USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$validate$;

DROP TRIGGER IF EXISTS products_outbound_claim_final_guard
ON products_outboundclaim;
CREATE CONSTRAINT TRIGGER products_outbound_claim_final_guard
AFTER INSERT OR UPDATE ON products_outboundclaim
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION products_validate_outbound_claim_final();
"""


REVERSE_SQL = r"""
DROP TRIGGER IF EXISTS products_outbound_claim_final_guard ON products_outboundclaim;
DROP TRIGGER IF EXISTS products_promotion_profile_final_guard
ON products_productpromotionprofile;
DROP FUNCTION IF EXISTS products_validate_outbound_claim_final();
DROP FUNCTION IF EXISTS products_validate_promotion_profile_final();

DROP TRIGGER IF EXISTS products_catalog_event_outbox_guard
ON products_catalogproducteventoutbox;
DROP TRIGGER IF EXISTS products_catalog_snapshot_head_guard
ON products_catalogproductsnapshothead;
DROP TRIGGER IF EXISTS products_catalog_snapshot_immutable_guard
ON products_catalogproductsnapshot;
DROP FUNCTION IF EXISTS products_guard_catalog_event_outbox();
DROP FUNCTION IF EXISTS products_guard_catalog_snapshot_head();
DROP FUNCTION IF EXISTS products_guard_catalog_snapshot_immutable();

CREATE OR REPLACE FUNCTION products_guard_promotion_profile_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $guard$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'ProductPromotionProfile rows are append-only';
    END IF;
    IF OLD.organization_id IS DISTINCT FROM NEW.organization_id
       OR OLD.product_id IS DISTINCT FROM NEW.product_id
       OR OLD.version IS DISTINCT FROM NEW.version
       OR OLD.supersedes_id IS DISTINCT FROM NEW.supersedes_id
       OR OLD.source_catalog_snapshot_id IS DISTINCT FROM NEW.source_catalog_snapshot_id
       OR OLD.source_truth_hash IS DISTINCT FROM NEW.source_truth_hash
       OR OLD.schema_version IS DISTINCT FROM NEW.schema_version
       OR OLD.draft_document IS DISTINCT FROM NEW.draft_document
       OR OLD.draft_hash IS DISTINCT FROM NEW.draft_hash
       OR OLD.generation_job_id IS DISTINCT FROM NEW.generation_job_id
       OR OLD.model_run_id IS DISTINCT FROM NEW.model_run_id
       OR OLD.prompt_version IS DISTINCT FROM NEW.prompt_version
       OR OLD.idempotency_key IS DISTINCT FROM NEW.idempotency_key
       OR OLD.created_by_id IS DISTINCT FROM NEW.created_by_id THEN
        RAISE EXCEPTION 'ProductPromotionProfile draft lineage is immutable';
    END IF;
    IF OLD.confirmed_hash <> '' AND (
       OLD.confirmed_document IS DISTINCT FROM NEW.confirmed_document
       OR OLD.confirmed_hash IS DISTINCT FROM NEW.confirmed_hash
       OR OLD.confirmed_by_id IS DISTINCT FROM NEW.confirmed_by_id
       OR OLD.confirmed_at IS DISTINCT FROM NEW.confirmed_at) THEN
        RAISE EXCEPTION 'ProductPromotionProfile confirmed content is immutable';
    END IF;
    IF OLD.published_catalog_snapshot_id IS NOT NULL
       AND OLD.published_catalog_snapshot_id IS DISTINCT FROM NEW.published_catalog_snapshot_id THEN
        RAISE EXCEPTION 'Published ProductSnapshot reference is immutable';
    END IF;
    RETURN NEW;
END;
$guard$;

DROP TRIGGER IF EXISTS products_promotion_profile_guard
ON products_productpromotionprofile;
CREATE TRIGGER products_promotion_profile_guard
BEFORE UPDATE OR DELETE ON products_productpromotionprofile
FOR EACH ROW EXECUTE FUNCTION products_guard_promotion_profile_mutation();

CREATE OR REPLACE FUNCTION products_guard_outbound_claim_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $guard$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'OutboundClaim rows are append-only';
    END IF;
    IF OLD.organization_id IS DISTINCT FROM NEW.organization_id
       OR OLD.profile_id IS DISTINCT FROM NEW.profile_id
       OR OLD.ordinal IS DISTINCT FROM NEW.ordinal
       OR OLD.claim_key IS DISTINCT FROM NEW.claim_key
       OR OLD.claim_type IS DISTINCT FROM NEW.claim_type
       OR OLD.language IS DISTINCT FROM NEW.language
       OR OLD.draft_text IS DISTINCT FROM NEW.draft_text
       OR OLD.draft_hash IS DISTINCT FROM NEW.draft_hash
       OR OLD.evidence_refs IS DISTINCT FROM NEW.evidence_refs
       OR OLD.approval_scope IS DISTINCT FROM NEW.approval_scope
       OR OLD.model_run_id IS DISTINCT FROM NEW.model_run_id THEN
        RAISE EXCEPTION 'OutboundClaim draft and evidence lineage are immutable';
    END IF;
    IF OLD.confirmed_hash <> '' AND (
       OLD.confirmed_text IS DISTINCT FROM NEW.confirmed_text
       OR OLD.confirmed_hash IS DISTINCT FROM NEW.confirmed_hash
       OR OLD.confirmed_by_id IS DISTINCT FROM NEW.confirmed_by_id
       OR OLD.confirmed_at IS DISTINCT FROM NEW.confirmed_at) THEN
        RAISE EXCEPTION 'OutboundClaim confirmed content is immutable';
    END IF;
    RETURN NEW;
END;
$guard$;

DROP TRIGGER IF EXISTS products_outbound_claim_guard
ON products_outboundclaim;
CREATE TRIGGER products_outbound_claim_guard
BEFORE UPDATE OR DELETE ON products_outboundclaim
FOR EACH ROW EXECUTE FUNCTION products_guard_outbound_claim_mutation();
"""


def install_postgres_integrity_guards(apps, schema_editor):
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(FORWARD_SQL)


def restore_previous_postgres_guards(apps, schema_editor):
    del apps
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(REVERSE_SQL)


class Migration(migrations.Migration):
    dependencies = [
        ("products", "0010_product_promotion_profiles"),
    ]

    operations = [
        migrations.RunPython(
            install_postgres_integrity_guards,
            restore_previous_postgres_guards,
        ),
    ]

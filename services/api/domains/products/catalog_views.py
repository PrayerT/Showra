import uuid

from django.core import signing
from django.utils import timezone
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from .catalog_auth import CatalogPortfolioReadPermission, CatalogServiceTokenAuthentication
from .catalog_portfolio import (
    CATALOG_PORTFOLIO_CONTRACT_VERSION,
    canonicalize,
    catalog_product_event_document,
    normalized_content_hash,
    prefixed_content_hash,
    snapshot_contract_document,
)
from .models import (
    CatalogPortfolioRevision,
    CatalogProductEventOutbox,
    CatalogProductSnapshot,
    CatalogProductSnapshotHead,
    CatalogPublicationStatus,
)

PORTFOLIO_CURSOR_SALT = "showra.catalog.portfolio.cursor.v1"
PORTFOLIO_CURSOR_MAX_AGE_SECONDS = 15 * 60
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
DEFAULT_EVENT_PAGE_SIZE = 100
MAX_EVENT_PAGE_SIZE = 500


class PortfolioCursorInvalidated(APIException):
    status_code = 409
    default_code = "CATALOG_PORTFOLIO_CURSOR_STALE"
    default_detail = "Catalog portfolio changed while paging; restart from the first page."


class CatalogSnapshotIntegrityError(APIException):
    status_code = 500
    default_code = "CATALOG_SNAPSHOT_INTEGRITY_ERROR"
    default_detail = "Catalog snapshot integrity verification failed."


class CatalogProductEventCursorAhead(APIException):
    status_code = 409
    default_code = "CATALOG_PRODUCT_EVENT_CURSOR_AHEAD"
    default_detail = "Product event cursor is ahead of the current Catalog event stream."


def _verified_contract_document(snapshot: CatalogProductSnapshot) -> dict:
    document = snapshot_contract_document(
        snapshot_id=snapshot.id,
        snapshot_version=snapshot.snapshot_version,
        product_sequence=snapshot.product_sequence,
        created_at=snapshot.snapshot_created_at,
        content=snapshot.content,
    )
    if normalized_content_hash(document) != snapshot.content_hash:
        raise CatalogSnapshotIntegrityError()
    return {**document, "content_hash": f"sha256:{snapshot.content_hash}"}


def _portfolio_revision(organization) -> int:
    return (
        CatalogPortfolioRevision.objects.filter(organization=organization)
        .values_list("revision", flat=True)
        .first()
        or 0
    )


def _portfolio_cursor(organization) -> str:
    rows = list(
        CatalogProductSnapshotHead.objects.filter(organization=organization)
        .order_by("product_id")
        .values(
            "product_id",
            "snapshot_id",
            "snapshot_version",
            "product_sequence",
            "snapshot__publication_status",
            "snapshot__content_hash",
        )
    )
    return prefixed_content_hash(rows)


def _parse_page_size(raw_value: str | None) -> int:
    if raw_value in (None, ""):
        return DEFAULT_PAGE_SIZE
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValidationError({"limit": "limit must be an integer."}) from error
    if value < 1 or value > MAX_PAGE_SIZE:
        raise ValidationError({"limit": f"limit must be between 1 and {MAX_PAGE_SIZE}."})
    return value


def _parse_event_page_size(raw_value: str | None) -> int:
    if raw_value in (None, ""):
        return DEFAULT_EVENT_PAGE_SIZE
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValidationError({"limit": "limit must be an integer."}) from error
    if value < 1 or value > MAX_EVENT_PAGE_SIZE:
        raise ValidationError({"limit": f"limit must be between 1 and {MAX_EVENT_PAGE_SIZE}."})
    return value


def _parse_event_cursor(raw_value: str | None) -> int:
    if raw_value in (None, ""):
        return 0
    try:
        value = int(raw_value)
    except ValueError as error:
        raise ValidationError({"after": "after must be an integer."}) from error
    if value < 0:
        raise ValidationError({"after": "after must be greater than or equal to 0."})
    return value


def _parse_status(raw_value: str | None) -> str:
    value = (raw_value or CatalogPublicationStatus.PUBLISHED).strip().upper()
    if value not in CatalogPublicationStatus.values:
        raise ValidationError(
            {"status": f"status must be one of {', '.join(CatalogPublicationStatus.values)}."}
        )
    return value


def _decode_cursor(raw_cursor: str) -> dict:
    try:
        payload = signing.loads(
            raw_cursor,
            salt=PORTFOLIO_CURSOR_SALT,
            max_age=PORTFOLIO_CURSOR_MAX_AGE_SECONDS,
        )
    except (signing.BadSignature, signing.SignatureExpired) as error:
        raise ValidationError({"cursor": "cursor is invalid or expired."}) from error
    if not isinstance(payload, dict) or payload.get("version") != "1.0":
        raise ValidationError({"cursor": "cursor payload is invalid."})
    return payload


def _encode_cursor(
    *, organization_id, revision, portfolio_cursor, after_product_id, status, limit
) -> str:
    return signing.dumps(
        {
            "version": "1.0",
            "catalog_organization_id": str(organization_id),
            "portfolio_revision": revision,
            "portfolio_cursor": portfolio_cursor,
            "after_product_id": str(after_product_id),
            "status": status,
            "limit": limit,
        },
        salt=PORTFOLIO_CURSOR_SALT,
        compress=True,
    )


def _snapshot_summary(head: CatalogProductSnapshotHead) -> dict:
    snapshot = head.snapshot
    document = _verified_contract_document(snapshot)
    content = snapshot.content
    commercial = content["commercial_constraints"]
    certifications = content["certification_snapshot"].get("certifications", [])
    critical_unknown_count = sum(
        1
        for fact in [
            *content["facts"],
            *content["applications"],
            *content["technical_constraints"],
        ]
        if fact["epistemic_type"] == "UNKNOWN"
    )
    if not commercial["constraints_known"]:
        critical_unknown_count += 1
    if content["capacity_snapshot"]["status"] == "UNKNOWN":
        critical_unknown_count += 1
    return {
        "product_id": str(head.product_id),
        "snapshot_id": str(snapshot.id),
        "snapshot_version": snapshot.snapshot_version,
        "sequence": snapshot.product_sequence,
        "name": content["product_name"],
        "model_number": content["model_number"],
        "category": content["category"],
        "status": snapshot.publication_status,
        "claim_summary": {
            "approved_count": len(content["approved_claims"]),
            "critical_unknown_count": critical_unknown_count,
        },
        "commercial_summary": {
            "allowed_regions": commercial["allowed_regions"],
            "moq": commercial["moq"],
            "lead_time_days": commercial["lead_time_days"],
            "constraints_known": commercial["constraints_known"],
        },
        "capacity_status": content["capacity_snapshot"]["status"],
        "certification_summary": certifications,
        "asset_summary": content["asset_summary"],
        "content_hash": document["content_hash"],
        "updated_at": document["created_at"],
    }


class CatalogPortfolioBaseView(APIView):
    authentication_classes = [CatalogServiceTokenAuthentication]
    permission_classes = [CatalogPortfolioReadPermission]


class CatalogProductSnapshotIndexView(CatalogPortfolioBaseView):
    def get(self, request):
        organization = request.catalog_organization
        raw_cursor = request.query_params.get("cursor", "").strip()
        revision_before = _portfolio_revision(organization)
        portfolio_cursor = _portfolio_cursor(organization)
        after_product_id = None
        if raw_cursor:
            cursor = _decode_cursor(raw_cursor)
            if cursor.get("catalog_organization_id") != str(organization.id):
                raise ValidationError({"cursor": "cursor belongs to another organization."})
            if (
                cursor.get("portfolio_revision") != revision_before
                or cursor.get("portfolio_cursor") != portfolio_cursor
            ):
                raise PortfolioCursorInvalidated()
            try:
                after_product_id = uuid.UUID(str(cursor.get("after_product_id")))
                limit = int(cursor["limit"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValidationError({"cursor": "cursor payload is invalid."}) from error
            if limit < 1 or limit > MAX_PAGE_SIZE:
                raise ValidationError({"cursor": "cursor page size is invalid."})
            status_value = _parse_status(str(cursor.get("status") or ""))
            requested_status = request.query_params.get("status")
            if requested_status and _parse_status(requested_status) != status_value:
                raise ValidationError({"cursor": "status cannot change while paging."})
            if request.query_params.get("limit") not in (None, "") and (
                _parse_page_size(request.query_params.get("limit")) != limit
            ):
                raise ValidationError({"cursor": "limit cannot change while paging."})
        else:
            limit = _parse_page_size(request.query_params.get("limit"))
            status_value = _parse_status(request.query_params.get("status"))

        heads = (
            CatalogProductSnapshotHead.objects.filter(
                organization=organization,
                snapshot__publication_status=status_value,
            )
            .select_related("snapshot")
            .order_by("product_id")
        )
        indexed_product_count = heads.count()
        if after_product_id:
            heads = heads.filter(product_id__gt=after_product_id)
        page = list(heads[: limit + 1])
        has_next = len(page) > limit
        page = page[:limit]
        products = [_snapshot_summary(head) for head in page]

        # Detect a concurrent portfolio mutation instead of returning a mixed revision.
        if (
            _portfolio_revision(organization) != revision_before
            or _portfolio_cursor(organization) != portfolio_cursor
        ):
            raise PortfolioCursorInvalidated()

        next_cursor = None
        if has_next and page:
            next_cursor = _encode_cursor(
                organization_id=organization.id,
                revision=revision_before,
                portfolio_cursor=portfolio_cursor,
                after_product_id=page[-1].product_id,
                status=status_value,
                limit=limit,
            )
        return Response(
            canonicalize(
                {
                    "contract_version": CATALOG_PORTFOLIO_CONTRACT_VERSION,
                    "catalog_organization_id": organization.id,
                    "portfolio_cursor": portfolio_cursor,
                    "indexed_product_count": indexed_product_count,
                    "products": products,
                    "next_cursor": next_cursor,
                    "generated_at": timezone.now(),
                }
            )
        )


class CatalogProductSnapshotDetailView(CatalogPortfolioBaseView):
    def get_snapshot(self, request, snapshot_id):
        snapshot = CatalogProductSnapshot.objects.filter(
            id=snapshot_id,
            organization=request.catalog_organization,
        ).first()
        if snapshot is None:
            raise NotFound()
        return snapshot

    def get(self, request, snapshot_id):
        return Response(_verified_contract_document(self.get_snapshot(request, snapshot_id)))


class CatalogProductSnapshotEvidenceView(CatalogProductSnapshotDetailView):
    def get(self, request, snapshot_id):
        snapshot = self.get_snapshot(request, snapshot_id)
        _verified_contract_document(snapshot)
        expected_refs = {
            item["evidence_id"]: item["content_hash"]
            for item in snapshot.content.get("evidence_refs", [])
        }
        for item in snapshot.evidence_bundle:
            evidence = dict(item)
            claimed_hash = evidence.pop("content_hash", None)
            actual_hash = prefixed_content_hash(evidence)
            if (
                claimed_hash != actual_hash
                or expected_refs.get(str(evidence.get("evidence_id"))) != actual_hash
            ):
                raise CatalogSnapshotIntegrityError()
        return Response(
            {
                "contract_version": CATALOG_PORTFOLIO_CONTRACT_VERSION,
                "catalog_organization_id": str(snapshot.organization_id),
                "snapshot_id": str(snapshot.id),
                "product_id": str(snapshot.product_id),
                "evidence": snapshot.evidence_bundle,
            }
        )


class CatalogProductEventListView(CatalogPortfolioBaseView):
    """Return a tenant-bound, monotonically ordered slice of the product event log."""

    def get(self, request):
        organization = request.catalog_organization
        after_cursor = _parse_event_cursor(request.query_params.get("after"))
        limit = _parse_event_page_size(request.query_params.get("limit"))
        last_event_cursor = _portfolio_revision(organization)
        if after_cursor > last_event_cursor:
            raise CatalogProductEventCursorAhead()

        event_rows = list(
            CatalogProductEventOutbox.objects.filter(
                organization=organization,
                portfolio_revision__gt=after_cursor,
                portfolio_revision__lte=last_event_cursor,
            ).order_by("portfolio_revision")[: limit + 1]
        )
        has_next = len(event_rows) > limit
        event_rows = event_rows[:limit]
        events = [catalog_product_event_document(event) for event in event_rows]
        next_cursor = event_rows[-1].portfolio_revision if has_next and event_rows else None

        return Response(
            canonicalize(
                {
                    "contract_version": CATALOG_PORTFOLIO_CONTRACT_VERSION,
                    "catalog_organization_id": organization.id,
                    "after_cursor": after_cursor,
                    "last_event_cursor": last_event_cursor,
                    "events": events,
                    "next_cursor": next_cursor,
                    "generated_at": timezone.now(),
                }
            )
        )

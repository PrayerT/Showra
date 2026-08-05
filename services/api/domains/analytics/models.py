from django.db import models
from django.utils import timezone

from domains.common.models import OrganizationScopedModel
from domains.pages.models import ShareLink, SharePage
from domains.products.models import Product


class BuyerSession(OrganizationScopedModel):
    page = models.ForeignKey(SharePage, on_delete=models.CASCADE, related_name="buyer_sessions")
    share_link = models.ForeignKey(ShareLink, null=True, blank=True, on_delete=models.SET_NULL)
    anonymous_id = models.CharField(max_length=160)
    identity_level = models.CharField(max_length=32, default="ANONYMOUS_SESSION")
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)
    country_code = models.CharField(max_length=2, blank=True)
    # Stable visit context and copied reporting dimensions. ShareLink/Page are
    # mutable navigation records and are never authoritative for old sessions.
    attribution_context_key = models.CharField(max_length=80, default="DIRECT")
    attribution_source = models.CharField(max_length=24, default="DIRECT")
    attribution_campaign = models.CharField(max_length=120, blank=True)
    attribution_owner_id = models.PositiveBigIntegerField(null=True, blank=True)
    attribution_owner_label = models.CharField(max_length=255, blank=True)
    attribution_link_id = models.UUIDField(null=True, blank=True)
    attribution_page_id = models.UUIDField(null=True, blank=True)
    attribution_page_name = models.CharField(max_length=255, blank=True)
    attribution_captured_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "page", "anonymous_id", "attribution_context_key"],
                name="unique_visit_attribution_session",
            )
        ]
        indexes = [
            models.Index(
                fields=["organization", "attribution_source", "first_seen_at"],
                name="session_org_attr_source_idx",
            ),
            models.Index(
                fields=["organization", "attribution_page_id", "first_seen_at"],
                name="session_org_attr_page_idx",
            ),
        ]

    @staticmethod
    def context_key(share_link):
        return f"LINK:{share_link.id}" if share_link else "DIRECT"

    def capture_attribution_snapshot(self):
        link = self.share_link if self.share_link_id else None
        page = self.page if self.page_id else (link.page if link else None)
        owner = link.owner if link and link.owner_id else None
        self.attribution_context_key = self.context_key(link)
        self.attribution_source = link.source if link else "DIRECT"
        self.attribution_campaign = link.campaign if link else ""
        self.attribution_owner_id = link.owner_id if link else None
        self.attribution_owner_label = (
            (owner.get_full_name() or owner.email or owner.username) if owner else ""
        )
        self.attribution_link_id = link.id if link else None
        self.attribution_page_id = page.id if page else None
        self.attribution_page_name = page.name if page else ""
        self.attribution_captured_at = timezone.now()

    def save(self, *args, **kwargs):
        if self._state.adding and not kwargs.get("raw", False):
            self.capture_attribution_snapshot()
        return super().save(*args, **kwargs)


class TrackingEvent(OrganizationScopedModel):
    event_id = models.UUIDField()
    session = models.ForeignKey(BuyerSession, on_delete=models.CASCADE, related_name="events")
    page = models.ForeignKey(SharePage, on_delete=models.CASCADE, related_name="events")
    product = models.ForeignKey(Product, null=True, blank=True, on_delete=models.SET_NULL)
    event_type = models.CharField(max_length=48)
    payload = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "event_id"], name="unique_org_tracking_event"
            )
        ]
        indexes = [
            models.Index(fields=["organization", "page", "-occurred_at"]),
            models.Index(fields=["organization", "event_type", "-occurred_at"]),
        ]

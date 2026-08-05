from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from domains.common.models import OrganizationScopedModel
from domains.pages.models import ShareLink, SharePage
from domains.products.models import Product, ProductVariant


class BuyerContact(OrganizationScopedModel):
    name = models.CharField(max_length=255)
    company = models.CharField(max_length=255, blank=True)
    country = models.CharField(max_length=80, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=80, blank=True)
    preferred_contact = models.CharField(max_length=16, default="EMAIL")


class InquiryStatus(models.TextChoices):
    SUBMITTED = "SUBMITTED", "Submitted"
    ACKNOWLEDGED = "ACKNOWLEDGED", "Acknowledged"
    QUOTING = "QUOTING", "Quoting"
    NEGOTIATING = "NEGOTIATING", "Negotiating"
    WON = "WON", "Won"
    LOST = "LOST", "Lost"
    SPAM = "SPAM", "Spam"


def default_first_response_due_at():
    return timezone.now() + timedelta(hours=24)


class Inquiry(OrganizationScopedModel):
    number = models.CharField(max_length=40)
    contact = models.ForeignKey(BuyerContact, on_delete=models.PROTECT, related_name="inquiries")
    page = models.ForeignKey(SharePage, null=True, blank=True, on_delete=models.SET_NULL)
    share_link = models.ForeignKey(ShareLink, null=True, blank=True, on_delete=models.SET_NULL)
    # Attribution is intentionally copied at inquiry creation time.  The page and
    # link records remain useful navigation references, but they are mutable and
    # therefore must never be the source of a historical report dimension.
    attribution_source = models.CharField(max_length=24, default="DIRECT")
    attribution_campaign = models.CharField(max_length=120, blank=True)
    attribution_owner_id = models.PositiveBigIntegerField(null=True, blank=True)
    attribution_owner_label = models.CharField(max_length=255, blank=True)
    attribution_link_id = models.UUIDField(null=True, blank=True)
    attribution_page_id = models.UUIDField(null=True, blank=True)
    attribution_page_name = models.CharField(max_length=255, blank=True)
    attribution_captured_at = models.DateTimeField(default=timezone.now)
    buyer_session_id = models.UUIDField(null=True, blank=True)
    status = models.CharField(max_length=24, choices=InquiryStatus, default=InquiryStatus.SUBMITTED)
    transaction_mode = models.CharField(max_length=24, default="QUOTE_REQUEST")
    target_delivery = models.DateField(null=True, blank=True)
    destination = models.CharField(max_length=255, blank=True)
    requirements = models.TextField(blank=True)
    trade_terms = models.CharField(max_length=80, blank=True)
    intent_score = models.PositiveSmallIntegerField(default=0)
    signal_summary = models.JSONField(default=dict, blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )
    first_response_due_at = models.DateTimeField(default=default_first_response_due_at)
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    last_contacted_at = models.DateTimeField(null=True, blank=True)
    next_follow_up_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    lost_reason = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "number"], name="unique_org_inquiry")
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "first_response_due_at"],
                name="inq_org_status_first_due_idx",
            ),
            models.Index(
                fields=["organization", "status", "next_follow_up_at"],
                name="inq_org_status_next_due_idx",
            ),
            models.Index(
                fields=["organization", "assigned_to", "status"],
                name="inq_org_assignee_status_idx",
            ),
            models.Index(
                fields=["organization", "attribution_source", "created_at"],
                name="inq_org_attr_source_idx",
            ),
            models.Index(
                fields=["organization", "attribution_page_id", "created_at"],
                name="inq_org_attr_page_idx",
            ),
        ]

    def capture_attribution_snapshot(self):
        """Freeze mutable share-link/page attribution before the inquiry is inserted."""

        link = self.share_link if self.share_link_id else None
        page = self.page if self.page_id else (link.page if link else None)
        owner = link.owner if link and link.owner_id else None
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


class InquiryItem(OrganizationScopedModel):
    inquiry = models.ForeignKey(Inquiry, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    variant = models.ForeignKey(ProductVariant, null=True, blank=True, on_delete=models.SET_NULL)
    quantity = models.PositiveIntegerField()
    variant_selection = models.JSONField(default=dict, blank=True)
    sample_requested = models.BooleanField(default=False)


class InquiryNote(OrganizationScopedModel):
    inquiry = models.ForeignKey(Inquiry, on_delete=models.CASCADE, related_name="notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    body = models.TextField()


class InquiryActivityChannel(models.TextChoices):
    EMAIL = "EMAIL", "Email"
    PHONE = "PHONE", "Phone"
    WHATSAPP = "WHATSAPP", "WhatsApp"
    OTHER = "OTHER", "Other"


class InquiryActivity(OrganizationScopedModel):
    inquiry = models.ForeignKey(Inquiry, on_delete=models.CASCADE, related_name="activities")
    channel = models.CharField(max_length=16, choices=InquiryActivityChannel)
    result = models.CharField(max_length=255, blank=True)
    note = models.TextField(blank=True)
    contacted_at = models.DateTimeField(default=timezone.now)
    next_follow_up_at = models.DateTimeField(null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        ordering = ["-contacted_at", "-created_at"]
        indexes = [models.Index(fields=["organization", "inquiry", "-contacted_at"])]


class Lead(OrganizationScopedModel):
    contact = models.ForeignKey(BuyerContact, on_delete=models.CASCADE, related_name="leads")
    page = models.ForeignKey(SharePage, null=True, blank=True, on_delete=models.SET_NULL)
    share_link = models.ForeignKey(ShareLink, null=True, blank=True, on_delete=models.SET_NULL)
    inquiry = models.OneToOneField(Inquiry, null=True, blank=True, on_delete=models.SET_NULL)
    status = models.CharField(max_length=24, default="NEW")
    intent_score = models.PositiveSmallIntegerField(default=0)
    signal_summary = models.JSONField(default=dict, blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )

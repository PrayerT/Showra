import secrets

from django.contrib.auth.hashers import check_password, make_password
from django.db import models

from domains.common.models import OrganizationScopedModel
from domains.products.models import Product


class SharePageType(models.TextChoices):
    PUBLIC_CATALOG = "PUBLIC_CATALOG", "Public catalog"
    TARGETED = "TARGETED", "Targeted sales page"
    QUICK_QUOTE = "QUICK_QUOTE", "Quick quote page"


class SharePageStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PUBLISHED = "PUBLISHED", "Published"
    EXPIRED = "EXPIRED", "Expired"
    PAUSED = "PAUSED", "Paused"
    ARCHIVED = "ARCHIVED", "Archived"


class ShareLinkSource(models.TextChoices):
    DIRECT = "DIRECT", "Direct"
    EMAIL = "EMAIL", "Email"
    WHATSAPP = "WHATSAPP", "WhatsApp"
    WECHAT = "WECHAT", "WeChat"
    TRADE_SHOW = "TRADE_SHOW", "Trade show"
    PARTNER = "PARTNER", "Partner"
    OTHER = "OTHER", "Other"


class SharePage(OrganizationScopedModel):
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=32, choices=SharePageType)
    status = models.CharField(max_length=24, choices=SharePageStatus, default=SharePageStatus.DRAFT)
    public_slug = models.SlugField(max_length=160, unique=True, null=True, blank=True)
    language = models.CharField(max_length=16, default="en")
    currency = models.CharField(max_length=3, default="USD")
    tracking_level = models.CharField(max_length=16, default="BASIC")
    seo_index = models.BooleanField(default=False)
    configuration = models.JSONField(default=dict, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)


class SharePageProduct(OrganizationScopedModel):
    page = models.ForeignKey(SharePage, on_delete=models.CASCADE, related_name="page_products")
    product = models.ForeignKey(
        Product, on_delete=models.CASCADE, related_name="share_page_entries"
    )
    position = models.PositiveIntegerField(default=0)
    is_visible = models.BooleanField(default=True)
    recipient_override = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["position", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["page", "product"], name="unique_share_page_product")
        ]


class ShareLink(OrganizationScopedModel):
    page = models.ForeignKey(SharePage, on_delete=models.CASCADE, related_name="share_links")
    token = models.CharField(max_length=64, unique=True, default=secrets.token_urlsafe)
    label = models.CharField(max_length=255, blank=True)
    recipient_name = models.CharField(max_length=255, blank=True)
    recipient_email = models.EmailField(blank=True)
    campaign = models.CharField(max_length=120, blank=True)
    source = models.CharField(
        max_length=24,
        choices=ShareLinkSource,
        default=ShareLinkSource.DIRECT,
    )
    owner = models.ForeignKey(
        "auth.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="owned_share_links",
    )
    password_hash = models.CharField(max_length=255, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "page", "campaign"],
                condition=models.Q(campaign__startswith="mcp:"),
                name="unique_mcp_share_link_campaign",
            )
        ]

    def set_password(self, password: str) -> None:
        self.password_hash = make_password(password) if password else ""

    def verify_password(self, password: str) -> bool:
        return not self.password_hash or check_password(password, self.password_hash)

from django.urls import path
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenRefreshView

from domains.accounts.views import (
    AuditLogListView,
    EmailLoginView,
    MeView,
    NotificationListView,
    NotificationReadView,
    OnboardingView,
    OrganizationDetailView,
    OrganizationListCreateView,
    OrganizationMemberDetailView,
    OrganizationMemberListCreateView,
)
from domains.ai.views import (
    GenerationJobActionView,
    GenerationJobDetailView,
    GenerationJobListView,
    OperatorCostView,
    OperatorModelRunDetailView,
    OperatorModelRunListView,
)
from domains.analytics.views import PublicEventBatchView
from domains.assets.views import (
    AssetContentView,
    AssetPackDetailView,
    AssetPackDownloadView,
    AssetPackItemApproveView,
    AssetPackItemRetryView,
    ProductAssetPackListCreateView,
    PublicAssetContentView,
)
from domains.capture.views import (
    CaptureAnswerView,
    CaptureCancelView,
    CaptureFinalizeView,
    CaptureMediaCompleteView,
    CaptureMediaContentView,
    CaptureMediaPresignView,
    CaptureNextQuestionView,
    CaptureSessionDetailView,
    CaptureSessionListCreateView,
    local_upload,
)
from domains.channels.views import (
    ChannelCallbackListView,
    ChannelConnectionActionView,
    ChannelConnectionDetailView,
    ChannelConnectionListCreateView,
    ChannelFeedCsvView,
    ChannelPublicationActionView,
    ChannelPublicationDetailView,
    ChannelPublicationListView,
    ChannelPublicationPublishView,
    ChannelPublicationRunDetailView,
    ChannelPublicationValidateView,
    PublicChannelCallbackView,
)
from domains.dashboard.attribution_views import (
    AttributionDetailView,
    AttributionExportView,
    AttributionSummaryView,
)
from domains.dashboard.views import OwnerCommandCenterView, OwnerDashboardSummaryView
from domains.inquiries.views import (
    InquiryActivityCreateView,
    InquiryAttentionView,
    InquiryDetailView,
    InquiryListView,
    InquiryNoteCreateView,
    InquiryStatusView,
    LeadListView,
    PublicInquiryCreateView,
)
from domains.integrations.views import (
    ExternalSkuMappingListCreateView,
    ExternalSystemConnectionActivateView,
    ExternalSystemConnectionDetailView,
    ExternalSystemConnectionListCreateView,
    ExternalSystemConnectionScheduleView,
    ExternalSystemConnectionSyncView,
    ExternalSystemConnectionTestView,
    ExternalSystemConnectionWarehousesView,
    FixtureWmsEventView,
    IntegrationMappingErrorListView,
    IntegrationSyncRunListView,
    IntegrationWebhookEventListView,
    InventoryAlertAcknowledgeView,
    InventoryAlertAssignView,
    InventoryAlertListView,
    InventoryAlertRuleDetailView,
    InventoryAlertRuleListCreateView,
    InventoryCsvImportView,
    InventoryDisplayPolicyView,
    InventorySnapshotListView,
    ProductCsvExportView,
    ProductCsvImportView,
    PublicInventoryWebhookView,
)
from domains.pages.growth_pages import (
    GrowthPageCreateView,
    GrowthPageDisableView,
    GrowthPagePublishView,
    GrowthPageValidateView,
)
from domains.pages.views import (
    PublicCatalogIndexView,
    PublicCatalogView,
    PublicProductView,
    PublicTargetedPageView,
    ShareLinkDetailView,
    ShareLinkListCreateView,
    SharePageAnalyticsView,
    SharePageDetailView,
    SharePageListCreateView,
    SharePageTransitionView,
)
from domains.products.catalog_views import (
    CatalogProductEventListView,
    CatalogProductSnapshotDetailView,
    CatalogProductSnapshotEvidenceView,
    CatalogProductSnapshotIndexView,
)
from domains.products.enterprise_declaration_views import ProductEnterpriseDeclarationView
from domains.products.promotion_profile_views import (
    ProductPromotionProfileBatchConfirmView,
    ProductPromotionProfileBatchGenerateView,
    ProductPromotionProfileBatchPublishView,
    ProductPromotionProfileConfirmView,
    ProductPromotionProfileDetailView,
    ProductPromotionProfileGenerateView,
    ProductPromotionProfileListCreateView,
    ProductPromotionProfilePublishView,
    ProductPromotionProfileSubmitView,
    ProductPromotionProfileWithdrawView,
)
from domains.products.views import (
    AttributeDefinitionDetailView,
    AttributeDefinitionListCreateView,
    CategoryAttributeDetailView,
    CategoryAttributeListCreateView,
    CategoryDetailView,
    CategoryListCreateView,
    ProductAssetDeleteView,
    ProductAssetVisibilityView,
    ProductClassifyView,
    ProductCommercialFactView,
    ProductDetailView,
    ProductFactView,
    ProductGenerateView,
    ProductImageBatchReviewView,
    ProductImageReviewView,
    ProductListCreateView,
    ProductLocalizationBatchView,
    ProductLocalizationCoverageView,
    ProductLocalizationDetailView,
    ProductLocalizationListView,
    ProductLocalizationTransitionView,
    ProductSchemaStateView,
    ProductTableSchemaView,
    ProductThreeDPreflightView,
    ProductThreeDReviewView,
    ProductTransitionView,
    ProductUpgradeView,
    ProductVariantListCreateView,
)
from domains.transactions.views import (
    ApprovalInboxView,
    ApprovalPolicyView,
    ContractSendView,
    CrmSyncView,
    FulfillmentOrderDetailView,
    FulfillmentOrderListView,
    InquiryQuoteListCreateView,
    InquiryTransactionTimelineView,
    MappingListView,
    OrchestrationRetryView,
    PaymentCheckoutView,
    PublicQuoteDecisionView,
    PublicQuotePdfView,
    PublicQuoteView,
    QuoteApprovalDecisionView,
    QuoteLifecycleView,
    QuotePdfView,
    QuoteSendView,
    QuoteSubmitApprovalView,
    QuoteVersionDetailView,
    QuoteVersionListCreateView,
    SandboxEventView,
    ShipmentDetailView,
    ShipmentManualView,
    TransactionProviderActionView,
    TransactionProviderListView,
    TransactionWebhookView,
    WebhookReceiptListView,
)


@api_view(["GET"])
@permission_classes([AllowAny])
def health(request):
    return Response({"status": "ok", "service": "showra-api"})


urlpatterns = [
    path("health", health, name="health"),
    path("auth/login", EmailLoginView.as_view(), name="auth-login"),
    path("auth/refresh", TokenRefreshView.as_view(), name="auth-refresh"),
    path("me", MeView.as_view(), name="me"),
    path("organizations", OrganizationListCreateView.as_view(), name="organization-list"),
    path("organizations/<uuid:pk>", OrganizationDetailView.as_view(), name="organization-detail"),
    path(
        "organizations/<uuid:pk>/members",
        OrganizationMemberListCreateView.as_view(),
        name="organization-members",
    ),
    path(
        "organizations/<uuid:pk>/members/<uuid:member_id>",
        OrganizationMemberDetailView.as_view(),
        name="organization-member-detail",
    ),
    path("audit-logs", AuditLogListView.as_view(), name="audit-log-list"),
    path("notifications", NotificationListView.as_view(), name="notification-list"),
    path("onboarding", OnboardingView.as_view(), name="onboarding"),
    path(
        "dashboard/owner-summary",
        OwnerDashboardSummaryView.as_view(),
        name="owner-dashboard-summary",
    ),
    path(
        "dashboard/owner-command-center",
        OwnerCommandCenterView.as_view(),
        name="owner-command-center",
    ),
    path(
        "dashboard/attribution",
        AttributionSummaryView.as_view(),
        name="attribution-summary",
    ),
    path(
        "dashboard/attribution/details",
        AttributionDetailView.as_view(),
        name="attribution-detail",
    ),
    path(
        "dashboard/attribution/export",
        AttributionExportView.as_view(),
        name="attribution-export",
    ),
    path(
        "notifications/<uuid:notification_id>/read",
        NotificationReadView.as_view(),
        name="notification-read",
    ),
    path(
        "channel-connections",
        ChannelConnectionListCreateView.as_view(),
        name="channel-connection-list",
    ),
    path(
        "channel-connections/<uuid:connection_id>",
        ChannelConnectionDetailView.as_view(),
        name="channel-connection-detail",
    ),
    path(
        "channel-connections/<uuid:connection_id>/callbacks",
        ChannelCallbackListView.as_view(),
        name="channel-callback-list",
    ),
    path(
        "channel-connections/<uuid:connection_id>/test",
        ChannelConnectionActionView.as_view(),
        {"action": "test"},
        name="channel-connection-test",
    ),
    path(
        "channel-connections/<uuid:connection_id>/activate",
        ChannelConnectionActionView.as_view(),
        {"action": "activate"},
        name="channel-connection-activate",
    ),
    path(
        "channel-connections/<uuid:connection_id>/pause",
        ChannelConnectionActionView.as_view(),
        {"action": "pause"},
        name="channel-connection-pause",
    ),
    path(
        "channel-publications/validate",
        ChannelPublicationValidateView.as_view(),
        name="channel-publication-validate",
    ),
    path(
        "channel-publications/publish",
        ChannelPublicationPublishView.as_view(),
        name="channel-publication-publish",
    ),
    path(
        "channel-publications/update",
        ChannelPublicationActionView.as_view(),
        {"action": "update"},
        name="channel-publication-update",
    ),
    path(
        "channel-publications/unpublish",
        ChannelPublicationActionView.as_view(),
        {"action": "unpublish"},
        name="channel-publication-unpublish",
    ),
    path(
        "channel-publications/feed.csv",
        ChannelFeedCsvView.as_view(),
        name="channel-feed-csv",
    ),
    path(
        "channel-publications",
        ChannelPublicationListView.as_view(),
        name="channel-publication-list",
    ),
    path(
        "channel-publications/<uuid:publication_id>",
        ChannelPublicationDetailView.as_view(),
        name="channel-publication-detail",
    ),
    path(
        "channel-publication-runs/<uuid:run_id>",
        ChannelPublicationRunDetailView.as_view(),
        name="channel-publication-run-detail",
    ),
    path(
        "public/channel-callbacks/<uuid:connection_id>",
        PublicChannelCallbackView.as_view(),
        name="public-channel-callback",
    ),
    path("capture-sessions", CaptureSessionListCreateView.as_view(), name="capture-session-list"),
    path(
        "capture-sessions/<uuid:session_id>",
        CaptureSessionDetailView.as_view(),
        name="capture-session-detail",
    ),
    path(
        "capture-sessions/<uuid:session_id>/media/presign",
        CaptureMediaPresignView.as_view(),
        name="capture-media-presign",
    ),
    path(
        "capture-sessions/<uuid:session_id>/media/complete",
        CaptureMediaCompleteView.as_view(),
        name="capture-media-complete",
    ),
    path(
        "capture-sessions/<uuid:session_id>/media/<uuid:media_id>/content",
        CaptureMediaContentView.as_view(),
        name="capture-media-content",
    ),
    path(
        "capture-sessions/<uuid:session_id>/answers",
        CaptureAnswerView.as_view(),
        name="capture-answer",
    ),
    path(
        "capture-sessions/<uuid:session_id>/next-question",
        CaptureNextQuestionView.as_view(),
        name="capture-next-question",
    ),
    path(
        "capture-sessions/<uuid:session_id>/finalize",
        CaptureFinalizeView.as_view(),
        name="capture-finalize",
    ),
    path(
        "capture-sessions/<uuid:session_id>/cancel",
        CaptureCancelView.as_view(),
        name="capture-cancel",
    ),
    path("local-uploads/<str:token>", local_upload, name="local-upload"),
    path(
        "catalog/product-snapshots",
        CatalogProductSnapshotIndexView.as_view(),
        name="catalog-product-snapshot-index",
    ),
    path(
        "catalog/product-snapshots/<uuid:snapshot_id>",
        CatalogProductSnapshotDetailView.as_view(),
        name="catalog-product-snapshot-detail",
    ),
    path(
        "catalog/product-snapshots/<uuid:snapshot_id>/evidence",
        CatalogProductSnapshotEvidenceView.as_view(),
        name="catalog-product-snapshot-evidence",
    ),
    path(
        "catalog/product-events",
        CatalogProductEventListView.as_view(),
        name="catalog-product-event-list",
    ),
    path(
        "catalog/growth-pages",
        GrowthPageCreateView.as_view(),
        name="catalog-growth-page-create",
    ),
    path(
        "catalog/growth-pages/<uuid:page_version_id>/publish",
        GrowthPagePublishView.as_view(),
        name="catalog-growth-page-publish",
    ),
    path(
        "catalog/growth-pages/<uuid:page_version_id>/validate",
        GrowthPageValidateView.as_view(),
        name="catalog-growth-page-validate",
    ),
    path(
        "catalog/growth-pages/<uuid:page_version_id>/disable",
        GrowthPageDisableView.as_view(),
        name="catalog-growth-page-disable",
    ),
    path("products", ProductListCreateView.as_view(), name="product-list"),
    path(
        "products/promotion-profiles/generate-batch",
        ProductPromotionProfileBatchGenerateView.as_view(),
        name="product-promotion-profile-generate-batch",
    ),
    path(
        "products/promotion-profiles/confirm-batch",
        ProductPromotionProfileBatchConfirmView.as_view(),
        name="product-promotion-profile-confirm-batch",
    ),
    path(
        "products/promotion-profiles/publish-batch",
        ProductPromotionProfileBatchPublishView.as_view(),
        name="product-promotion-profile-publish-batch",
    ),
    path(
        "products/<uuid:product_id>/promotion-profiles",
        ProductPromotionProfileListCreateView.as_view(),
        name="product-promotion-profile-list",
    ),
    path(
        "products/<uuid:product_id>/promotion-profiles/<uuid:profile_id>",
        ProductPromotionProfileDetailView.as_view(),
        name="product-promotion-profile-detail",
    ),
    path(
        "products/<uuid:product_id>/promotion-profiles/generate",
        ProductPromotionProfileGenerateView.as_view(),
        name="product-promotion-profile-generate",
    ),
    path(
        "products/<uuid:product_id>/promotion-profiles/<uuid:profile_id>/submit",
        ProductPromotionProfileSubmitView.as_view(),
        name="product-promotion-profile-submit",
    ),
    path(
        "products/<uuid:product_id>/promotion-profiles/<uuid:profile_id>/confirm",
        ProductPromotionProfileConfirmView.as_view(),
        name="product-promotion-profile-confirm",
    ),
    path(
        "products/<uuid:product_id>/promotion-profiles/<uuid:profile_id>/publish",
        ProductPromotionProfilePublishView.as_view(),
        name="product-promotion-profile-publish",
    ),
    path(
        "products/<uuid:product_id>/promotion-profiles/<uuid:profile_id>/withdraw",
        ProductPromotionProfileWithdrawView.as_view(),
        name="product-promotion-profile-withdraw",
    ),
    path(
        "products/localizations/batch",
        ProductLocalizationBatchView.as_view(),
        name="product-localization-batch",
    ),
    path(
        "products/<uuid:product_id>/localizations",
        ProductLocalizationListView.as_view(),
        name="product-localization-list",
    ),
    path(
        "products/<uuid:product_id>/localizations/coverage",
        ProductLocalizationCoverageView.as_view(),
        name="product-localization-coverage",
    ),
    path(
        "products/<uuid:product_id>/localizations/<str:language>",
        ProductLocalizationDetailView.as_view(),
        name="product-localization-detail",
    ),
    path(
        "products/<uuid:product_id>/localizations/<str:language>/<str:action>",
        ProductLocalizationTransitionView.as_view(),
        name="product-localization-transition",
    ),
    path("products/export.csv", ProductCsvExportView.as_view(), name="product-csv-export"),
    path("products/table-schema", ProductTableSchemaView.as_view(), name="product-table-schema"),
    path("products/<uuid:pk>", ProductDetailView.as_view(), name="product-detail"),
    path(
        "products/<uuid:product_id>/schema-state",
        ProductSchemaStateView.as_view(),
        name="product-schema-state",
    ),
    path(
        "products/<uuid:product_id>/classify",
        ProductClassifyView.as_view(),
        name="product-classify",
    ),
    path(
        "products/<uuid:product_id>/variants",
        ProductVariantListCreateView.as_view(),
        name="product-variant-list",
    ),
    path("categories", CategoryListCreateView.as_view(), name="category-list"),
    path("categories/<uuid:category_id>", CategoryDetailView.as_view(), name="category-detail"),
    path(
        "categories/<uuid:category_id>/attributes",
        CategoryAttributeListCreateView.as_view(),
        name="category-attribute-list",
    ),
    path(
        "categories/<uuid:category_id>/attributes/<uuid:attribute_id>",
        CategoryAttributeDetailView.as_view(),
        name="category-attribute-detail",
    ),
    path(
        "attribute-definitions",
        AttributeDefinitionListCreateView.as_view(),
        name="attribute-definition-list",
    ),
    path(
        "attribute-definitions/<uuid:attribute_id>",
        AttributeDefinitionDetailView.as_view(),
        name="attribute-definition-detail",
    ),
    path(
        "products/<uuid:product_id>/facts/<slug:field_key>",
        ProductFactView.as_view(),
        name="product-fact",
    ),
    path(
        "products/<uuid:product_id>/commercial-facts/<slug:field_key>",
        ProductCommercialFactView.as_view(),
        name="product-commercial-fact",
    ),
    path(
        "products/<uuid:product_id>/enterprise-declarations",
        ProductEnterpriseDeclarationView.as_view(),
        name="product-enterprise-declaration",
    ),
    path(
        "products/<uuid:product_id>/upgrade", ProductUpgradeView.as_view(), name="product-upgrade"
    ),
    path(
        "products/<uuid:product_id>/generate/<slug:asset_kind>",
        ProductGenerateView.as_view(),
        name="product-generate",
    ),
    path(
        "products/<uuid:product_id>/generate/<slug:asset_kind>/preflight",
        ProductThreeDPreflightView.as_view(),
        name="product-3d-preflight",
    ),
    path(
        "products/<uuid:product_id>/assets/<uuid:asset_id>",
        ProductAssetDeleteView.as_view(),
        name="product-asset-delete",
    ),
    path(
        "products/<uuid:product_id>/assets/<uuid:asset_id>/visibility",
        ProductAssetVisibilityView.as_view(),
        name="product-asset-visibility",
    ),
    path(
        "products/assets/image-review/batch",
        ProductImageBatchReviewView.as_view(),
        name="product-image-review-batch",
    ),
    path(
        "products/<uuid:product_id>/assets/<uuid:asset_id>/image-review",
        ProductImageReviewView.as_view(),
        name="product-image-review",
    ),
    path(
        "products/<uuid:product_id>/assets/<uuid:asset_id>/3d-review",
        ProductThreeDReviewView.as_view(),
        name="product-3d-review",
    ),
    path(
        "products/<uuid:product_id>/asset-packs",
        ProductAssetPackListCreateView.as_view(),
        name="product-asset-pack-list",
    ),
    path(
        "products/<uuid:product_id>/<slug:action>",
        ProductTransitionView.as_view(),
        name="product-transition",
    ),
    path("assets/<uuid:asset_id>/content", AssetContentView.as_view(), name="asset-content"),
    path("asset-packs/<uuid:pack_id>", AssetPackDetailView.as_view(), name="asset-pack-detail"),
    path(
        "asset-packs/<uuid:pack_id>/items/<uuid:item_id>/retry",
        AssetPackItemRetryView.as_view(),
        name="asset-pack-item-retry",
    ),
    path(
        "asset-packs/<uuid:pack_id>/items/<uuid:item_id>/approve",
        AssetPackItemApproveView.as_view(),
        name="asset-pack-item-approve",
    ),
    path(
        "asset-packs/<uuid:pack_id>/download",
        AssetPackDownloadView.as_view(),
        name="asset-pack-download",
    ),
    path("pages", SharePageListCreateView.as_view(), name="share-page-list"),
    path("pages/<uuid:page_id>", SharePageDetailView.as_view(), name="share-page-detail"),
    path("pages/<uuid:page_id>/links", ShareLinkListCreateView.as_view(), name="share-link-list"),
    path(
        "pages/<uuid:page_id>/links/<uuid:link_id>",
        ShareLinkDetailView.as_view(),
        name="share-link-detail",
    ),
    path(
        "pages/<uuid:page_id>/analytics",
        SharePageAnalyticsView.as_view(),
        name="share-page-analytics",
    ),
    path(
        "pages/<uuid:page_id>/<slug:action>",
        SharePageTransitionView.as_view(),
        name="share-page-transition",
    ),
    path("inquiries", InquiryListView.as_view(), name="inquiry-list"),
    path("inquiries/attention", InquiryAttentionView.as_view(), name="inquiry-attention"),
    path("inquiries/<uuid:inquiry_id>", InquiryDetailView.as_view(), name="inquiry-detail"),
    path("inquiries/<uuid:inquiry_id>/status", InquiryStatusView.as_view(), name="inquiry-status"),
    path("inquiries/<uuid:inquiry_id>/notes", InquiryNoteCreateView.as_view(), name="inquiry-note"),
    path(
        "inquiries/<uuid:inquiry_id>/activities",
        InquiryActivityCreateView.as_view(),
        name="inquiry-activity",
    ),
    path("leads", LeadListView.as_view(), name="lead-list"),
    path("jobs", GenerationJobListView.as_view(), name="job-list"),
    path("jobs/<uuid:pk>", GenerationJobDetailView.as_view(), name="job-detail"),
    path("jobs/<uuid:pk>/<slug:action>", GenerationJobActionView.as_view(), name="job-action"),
    path(
        "integrations",
        ExternalSystemConnectionListCreateView.as_view(),
        name="integration-list",
    ),
    path(
        "integrations/<uuid:connection_id>",
        ExternalSystemConnectionDetailView.as_view(),
        name="integration-detail",
    ),
    path(
        "integrations/<uuid:connection_id>/test",
        ExternalSystemConnectionTestView.as_view(),
        name="integration-test",
    ),
    path(
        "integrations/<uuid:connection_id>/activate",
        ExternalSystemConnectionActivateView.as_view(),
        name="integration-activate",
    ),
    path(
        "integrations/<uuid:connection_id>/sync",
        ExternalSystemConnectionSyncView.as_view(),
        name="integration-sync",
    ),
    path(
        "integrations/<uuid:connection_id>/schedule",
        ExternalSystemConnectionScheduleView.as_view(),
        name="integration-schedule",
    ),
    path(
        "integrations/<uuid:connection_id>/warehouses",
        ExternalSystemConnectionWarehousesView.as_view(),
        name="integration-warehouses",
    ),
    path(
        "integrations/<uuid:connection_id>/fixture/events",
        FixtureWmsEventView.as_view(),
        name="integration-fixture-event",
    ),
    path(
        "integrations/<uuid:connection_id>/sku-mappings",
        ExternalSkuMappingListCreateView.as_view(),
        name="integration-sku-mapping-list",
    ),
    path(
        "integrations/<uuid:connection_id>/inventory-snapshots",
        InventorySnapshotListView.as_view(),
        name="integration-inventory-snapshot-list",
    ),
    path(
        "integrations/<uuid:connection_id>/inventory/import",
        InventoryCsvImportView.as_view(),
        name="integration-inventory-import",
    ),
    path(
        "integrations/<uuid:connection_id>/products/import",
        ProductCsvImportView.as_view(),
        name="integration-product-import",
    ),
    path(
        "integrations/<uuid:connection_id>/sync-runs",
        IntegrationSyncRunListView.as_view(),
        name="integration-sync-run-list",
    ),
    path(
        "integrations/<uuid:connection_id>/mapping-errors",
        IntegrationMappingErrorListView.as_view(),
        name="integration-mapping-errors",
    ),
    path(
        "integrations/<uuid:connection_id>/webhook-events",
        IntegrationWebhookEventListView.as_view(),
        name="integration-webhook-events",
    ),
    path(
        "public/integrations/webhooks/<uuid:connection_id>",
        PublicInventoryWebhookView.as_view(),
        name="public-inventory-webhook",
    ),
    path(
        "inventory-display-policy",
        InventoryDisplayPolicyView.as_view(),
        name="inventory-display-policy",
    ),
    path(
        "inventory-alert-rules",
        InventoryAlertRuleListCreateView.as_view(),
        name="inventory-alert-rule-list",
    ),
    path(
        "inventory-alert-rules/<uuid:rule_id>",
        InventoryAlertRuleDetailView.as_view(),
        name="inventory-alert-rule-detail",
    ),
    path("inventory-alerts", InventoryAlertListView.as_view(), name="inventory-alert-list"),
    path(
        "inventory-alerts/<uuid:alert_id>/acknowledge",
        InventoryAlertAcknowledgeView.as_view(),
        name="inventory-alert-acknowledge",
    ),
    path(
        "inventory-alerts/<uuid:alert_id>/assign",
        InventoryAlertAssignView.as_view(),
        name="inventory-alert-assign",
    ),
    path("operator/model-runs", OperatorModelRunListView.as_view(), name="operator-model-runs"),
    path(
        "operator/model-runs/<uuid:run_id>",
        OperatorModelRunDetailView.as_view(),
        name="operator-model-run",
    ),
    path("operator/costs", OperatorCostView.as_view(), name="operator-costs"),
    path("public/catalogs", PublicCatalogIndexView.as_view(), name="public-catalog-index"),
    path("public/catalogs/<slug:slug>", PublicCatalogView.as_view(), name="public-catalog"),
    path("public/share/<str:token>", PublicTargetedPageView.as_view(), name="public-targeted-page"),
    path(
        "public/pages/<uuid:page_id>/products/<uuid:product_id>",
        PublicProductView.as_view(),
        name="public-product",
    ),
    path(
        "public/assets/<uuid:asset_id>/content",
        PublicAssetContentView.as_view(),
        name="public-asset-content",
    ),
    path("public/events/batch", PublicEventBatchView.as_view(), name="public-event-batch"),
    path("public/inquiries", PublicInquiryCreateView.as_view(), name="public-inquiry-create"),
    path(
        "inquiries/<uuid:inquiry_id>/quotes",
        InquiryQuoteListCreateView.as_view(),
        name="inquiry-quotes",
    ),
    path(
        "inquiries/<uuid:inquiry_id>/transaction-timeline",
        InquiryTransactionTimelineView.as_view(),
        name="inquiry-transaction-timeline",
    ),
    path(
        "quotes/<uuid:quote_id>/versions",
        QuoteVersionListCreateView.as_view(),
        name="quote-versions",
    ),
    path(
        "quotes/<uuid:quote_id>/versions/<int:version_number>",
        QuoteVersionDetailView.as_view(),
        name="quote-version-detail",
    ),
    path(
        "quotes/<uuid:quote_id>/versions/<int:version_number>/pdf",
        QuotePdfView.as_view(),
        name="quote-pdf",
    ),
    path(
        "quotes/<uuid:quote_id>/submit-approval",
        QuoteSubmitApprovalView.as_view(),
        name="quote-submit-approval",
    ),
    path(
        "quotes/<uuid:quote_id>/approve",
        QuoteApprovalDecisionView.as_view(),
        {"decision": "approve"},
        name="quote-approve",
    ),
    path(
        "quotes/<uuid:quote_id>/reject",
        QuoteApprovalDecisionView.as_view(),
        {"decision": "reject"},
        name="quote-reject",
    ),
    path("quotes/<uuid:quote_id>/send", QuoteSendView.as_view(), name="quote-send"),
    path(
        "quotes/<uuid:quote_id>/<slug:action>",
        QuoteLifecycleView.as_view(),
        name="quote-lifecycle",
    ),
    path("approval-policy", ApprovalPolicyView.as_view(), name="approval-policy"),
    path("approvals", ApprovalInboxView.as_view(), name="approval-inbox"),
    path("orders", FulfillmentOrderListView.as_view(), name="fulfillment-order-list"),
    path(
        "orders/<uuid:order_id>",
        FulfillmentOrderDetailView.as_view(),
        name="fulfillment-order-detail",
    ),
    path(
        "transaction-providers", TransactionProviderListView.as_view(), name="transaction-providers"
    ),
    path(
        "transaction-providers/<slug:kind>/<slug:action>",
        TransactionProviderActionView.as_view(),
        name="transaction-provider-action",
    ),
    path("contracts/<uuid:contract_id>/send", ContractSendView.as_view(), name="contract-send"),
    path(
        "payments/<uuid:payment_id>/checkout",
        PaymentCheckoutView.as_view(),
        name="payment-checkout",
    ),
    path("shipments/<uuid:shipment_id>", ShipmentDetailView.as_view(), name="shipment-detail"),
    path(
        "shipments/<uuid:shipment_id>/manual", ShipmentManualView.as_view(), name="shipment-manual"
    ),
    path("crm/sync", CrmSyncView.as_view(), name="crm-sync"),
    path("crm/mappings", MappingListView.as_view(), name="crm-mappings"),
    path(
        "transactions/sandbox/events", SandboxEventView.as_view(), name="transaction-sandbox-event"
    ),
    path(
        "transactions/webhook-receipts",
        WebhookReceiptListView.as_view(),
        name="transaction-webhook-receipts",
    ),
    path(
        "transactions/steps/<uuid:step_id>/retry",
        OrchestrationRetryView.as_view(),
        name="transaction-step-retry",
    ),
    path(
        "public/transactions/webhooks/<slug:provider>",
        TransactionWebhookView.as_view(),
        name="transaction-webhook",
    ),
    path("public/quotes/<str:token>", PublicQuoteView.as_view(), name="public-quote"),
    path("public/quotes/<str:token>/pdf", PublicQuotePdfView.as_view(), name="public-quote-pdf"),
    path(
        "public/quotes/<str:token>/<slug:decision>",
        PublicQuoteDecisionView.as_view(),
        name="public-quote-decision",
    ),
]

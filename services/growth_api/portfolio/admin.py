from django.contrib import admin

from common.admin import ReadOnlyLedgerAdmin

from .models import (
    CatalogEventReceipt,
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    OpportunityBacklogItem,
    PortfolioReadModel,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductMarketHypothesis,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
    ScenarioManifestItem,
    SimulationOverride,
    SimulationScenario,
)


@admin.register(PortfolioReadModel)
class PortfolioReadModelAdmin(ReadOnlyLedgerAdmin):
    list_display = (
        "id",
        "organization",
        "product_name",
        "publication_status",
        "catalog_snapshot_version",
        "sequence",
    )
    list_filter = ("publication_status", "capacity_status", "reconcile_required")
    search_fields = ("product_name", "model_number", "organization__name")


@admin.register(SimulationScenario)
class SimulationScenarioAdmin(ReadOnlyLedgerAdmin):
    list_display = (
        "id",
        "organization",
        "name",
        "version",
        "execution_mode",
        "execution_profile",
        "status",
    )
    list_filter = ("execution_mode", "execution_profile", "status")


@admin.register(ProductPromotionAssessment)
class ProductPromotionAssessmentAdmin(ReadOnlyLedgerAdmin):
    list_display = (
        "id",
        "organization",
        "catalog_product_id",
        "status",
        "assessment_version",
    )
    list_filter = ("execution_mode", "status")


@admin.register(ProductMarketHypothesis)
class ProductMarketHypothesisAdmin(ReadOnlyLedgerAdmin):
    list_display = (
        "id",
        "organization",
        "application_scenario",
        "geographic_region",
        "status",
        "product_market_score",
    )
    list_filter = ("execution_mode", "status", "preferred_channel")


for model in (
    CatalogOrganizationLink,
    CatalogPortfolioSyncState,
    CatalogEventReceipt,
    ScenarioManifestItem,
    SimulationOverride,
    PortfolioSnapshot,
    PortfolioSnapshotItem,
    ProductSnapshot,
    ProductPromotionGateResult,
    OpportunityBacklogItem,
):
    admin.site.register(model, ReadOnlyLedgerAdmin)

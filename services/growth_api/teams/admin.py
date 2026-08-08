from django.contrib import admin

from common.admin import ReadOnlyLedgerAdmin

from .models import CompanyGrowthTeam, GrowthMandate


@admin.register(CompanyGrowthTeam)
class CompanyGrowthTeamAdmin(ReadOnlyLedgerAdmin):
    list_display = ("id", "organization", "status", "version", "updated_at")
    list_filter = ("status",)
    search_fields = ("organization__name", "organization__slug")


@admin.register(GrowthMandate)
class GrowthMandateAdmin(ReadOnlyLedgerAdmin):
    list_display = (
        "id",
        "organization",
        "company_growth_team",
        "execution_mode",
        "version",
        "status",
    )
    list_filter = ("execution_mode", "status")
    search_fields = ("organization__name", "organization__slug")

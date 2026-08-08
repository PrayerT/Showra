from django.contrib import admin

from common.admin import ReadOnlyLedgerAdmin

from .models import AuditEvent

admin.site.register(AuditEvent, ReadOnlyLedgerAdmin)

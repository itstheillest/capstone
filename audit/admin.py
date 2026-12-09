from django.contrib import admin

from .models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("timestamp", "action_type", "submission", "actor", "ip_address")
    list_filter = ("action_type",)
    readonly_fields = [f.name for f in AuditLog._meta.fields]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if request.user.is_superuser:
            return qs
        if request.user.groups.filter(name="AuditLogViewers").exists():
            return qs.filter(actor=request.user)
        return qs

    def has_delete_permission(self, request, obj=None):
        # Audit trail must be append-only.
        return False

    def has_change_permission(self, request, obj=None):
        return False
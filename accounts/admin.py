from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import EmailOTP, User


def _delete_user_submission_files(users):
    from reviews.models import SubmissionVersion

    user_ids = [u.id for u in users if u is not None]
    if not user_ids:
        return
    for ver in SubmissionVersion.objects.filter(submission__student_id__in=user_ids):
        if ver.pdf_file and ver.pdf_file.name:
            try:
                ver.pdf_file.delete(save=False)
            except Exception:
                pass
        if ver.preview_pdf and ver.preview_pdf.name:
            try:
                ver.preview_pdf.delete(save=False)
            except Exception:
                pass


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ("full_name", "email", "enrollment_id", "role", "batch", "must_set_password", "is_active")
    list_filter = ("role", "batch", "must_set_password", "is_active")
    search_fields = ("full_name", "email", "enrollment_id")
    ordering = ("role", "full_name")

    fieldsets = (
        (None, {"fields": ("email", "enrollment_id", "password")}),
        ("Profile", {"fields": ("full_name", "role", "batch", "department_or_domain")}),
        ("Auth Flags", {"fields": ("must_set_password", "is_active", "is_staff", "is_superuser")}),
        ("Permissions", {"fields": ("groups", "user_permissions")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": (
                    "email",
                    "enrollment_id",
                    "full_name",
                    "role",
                    "batch",
                    "password1",
                    "password2",
                    "must_set_password",
                ),
            },
        ),
    )

    def delete_model(self, request, obj):
        _delete_user_submission_files([obj])
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        _delete_user_submission_files(list(queryset))
        super().delete_queryset(request, queryset)


@admin.register(EmailOTP)
class EmailOTPAdmin(admin.ModelAdmin):
    list_display = ("user", "created_at", "expires_at", "attempts", "is_used")
    list_filter = ("is_used",)
    search_fields = ("user__email", "user__enrollment_id")

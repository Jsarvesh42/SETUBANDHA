from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin

from .models import EmailOTP, User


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


@admin.register(EmailOTP)
class EmailOTPAdmin(admin.ModelAdmin):
    list_display = ("user", "created_at", "expires_at", "attempts", "is_used")
    list_filter = ("is_used",)
    search_fields = ("user__email", "user__enrollment_id")

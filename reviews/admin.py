from django.contrib import admin

from .models import ActivityLog, ReviewFeedback, Submission, SubmissionComment, SubmissionVersion


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("title", "student", "iks_domain", "status", "review_visibility", "updated_at")
    list_filter = ("status", "review_visibility", "iks_domain")
    search_fields = ("title", "student__full_name", "student__enrollment_id", "iks_domain")
    filter_horizontal = ("assigned_teachers",)


@admin.register(SubmissionVersion)
class SubmissionVersionAdmin(admin.ModelAdmin):
    list_display = ("submission", "version_number", "uploaded_by", "created_at")
    list_filter = ("version_number",)


@admin.register(ReviewFeedback)
class ReviewFeedbackAdmin(admin.ModelAdmin):
    list_display = ("submission", "version", "reviewer", "recommendation", "created_at")
    list_filter = ("recommendation",)


@admin.register(ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "submission", "actor", "action")
    list_filter = ("action",)
    search_fields = ("submission__title", "actor__full_name", "action", "details")


@admin.register(SubmissionComment)
class SubmissionCommentAdmin(admin.ModelAdmin):
    list_display = ("submission", "version", "author", "page_ref", "is_internal", "created_at")
    list_filter = ("is_internal",)
    search_fields = ("submission__title", "author__full_name", "body")

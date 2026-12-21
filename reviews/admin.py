from django.contrib import admin

from .models import (
    ActivityLog,
    AnnotationReply,
    PdfAnnotation,
    PortalNotification,
    ReviewFeedback,
    Submission,
    SubmissionComment,
    SubmissionVersion,
)


@admin.register(Submission)
class SubmissionAdmin(admin.ModelAdmin):
    list_display = ("title", "submission_type", "student", "iks_domain", "status", "review_visibility", "updated_at")
    list_filter = ("submission_type", "status", "review_visibility", "iks_domain")
    search_fields = ("title", "student__full_name", "student__enrollment_id", "co_authors__full_name", "iks_domain")
    filter_horizontal = ("co_authors", "assigned_teachers")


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


@admin.register(PdfAnnotation)
class PdfAnnotationAdmin(admin.ModelAdmin):
    list_display = (
        "submission",
        "version",
        "page_number",
        "annotation_type",
        "color",
        "author",
        "is_internal",
        "is_resolved",
        "created_at",
    )
    list_filter = ("annotation_type", "color", "is_internal", "is_resolved")
    search_fields = ("submission__title", "author__full_name", "selected_text", "body")


@admin.register(AnnotationReply)
class AnnotationReplyAdmin(admin.ModelAdmin):
    list_display = ("annotation", "author", "created_at")
    search_fields = ("author__full_name", "body")


@admin.register(PortalNotification)
class PortalNotificationAdmin(admin.ModelAdmin):
    list_display = ("recipient", "title", "level", "is_read", "created_at")
    list_filter = ("level", "is_read")
    search_fields = ("recipient__email", "title", "message")

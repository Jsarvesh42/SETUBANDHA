from django.urls import path

from . import views

app_name = "reviews"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("student-tracker/", views.student_tracker_view, name="student_tracker"),
    path("student-tracker/delete/<int:user_id>/", views.delete_student_account_admin_view, name="delete_student_account_admin"),
    path("student-tracker/bulk-delete/", views.bulk_delete_students_admin_view, name="bulk_delete_students_admin"),
    path("submissions/new/", views.submission_create_view, name="submission_create"),
    path("submissions/<int:pk>/", views.submission_detail_view, name="submission_detail"),
    path("submissions/<int:pk>/comment/", views.add_comment_view, name="add_comment"),
    path(
        "submissions/<int:pk>/comment/<int:comment_id>/delete/",
        views.delete_comment_view,
        name="delete_comment",
    ),
    path("submissions/<int:pk>/revise/", views.upload_revision_view, name="upload_revision"),
    path("submissions/<int:pk>/review/", views.submit_review_view, name="submit_review"),
    path("submissions/<int:pk>/assign/", views.assign_reviewers_view, name="assign_reviewers"),
    path("submissions/<int:pk>/delete/", views.delete_submission_view, name="delete_submission"),
    path("submissions/<int:pk>/co-authors/add/", views.add_coauthor_view, name="add_coauthor"),
    path(
        "submissions/<int:pk>/co-authors/<int:user_id>/remove/",
        views.remove_coauthor_view,
        name="remove_coauthor",
    ),
    path("submissions/<int:pk>/archive-drive/", views.archive_submission_drive_view, name="archive_submission_drive"),
    path(
        "submissions/<int:pk>/version/<int:version_id>/pdf/",
        views.download_version_pdf_view,
        name="download_version_pdf",
    ),
    path(
        "submissions/<int:pk>/version/<int:version_id>/export/",
        views.export_annotated_version_view,
        name="export_annotated_version",
    ),
    path(
        "submissions/<int:pk>/version/<int:version_id>/import-gdoc-comments/",
        views.import_gdoc_comments_view,
        name="import_gdoc_comments",
    ),
    path(
        "submissions/<int:pk>/version/<int:version_id>/annotations/",
        views.version_annotations_api_view,
        name="version_annotations_api",
    ),
    path(
        "submissions/<int:pk>/annotations/<int:annotation_id>/",
        views.annotation_detail_api_view,
        name="annotation_detail_api",
    ),
    path(
        "submissions/<int:pk>/annotations/<int:annotation_id>/replies/",
        views.annotation_reply_api_view,
        name="annotation_reply_api",
    ),
    path("export/progress.csv", views.export_progress_csv_view, name="export_progress_csv"),
    path("api/students/search/", views.search_students_api_view, name="search_students_api"),
    path("notifications/<int:notif_id>/dismiss/", views.dismiss_notification_view, name="dismiss_notification"),
    path("notifications/dismiss-all/", views.dismiss_all_notifications_view, name="dismiss_all_notifications"),
]

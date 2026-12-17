from django.urls import path

from . import views

app_name = "reviews"

urlpatterns = [
    path("", views.dashboard_view, name="dashboard"),
    path("submissions/new/", views.submission_create_view, name="submission_create"),
    path("submissions/<int:pk>/", views.submission_detail_view, name="submission_detail"),
    path("submissions/<int:pk>/comment/", views.add_comment_view, name="add_comment"),
    path("submissions/<int:pk>/revise/", views.upload_revision_view, name="upload_revision"),
    path("submissions/<int:pk>/review/", views.submit_review_view, name="submit_review"),
    path("submissions/<int:pk>/assign/", views.assign_reviewers_view, name="assign_reviewers"),
    path(
        "submissions/<int:pk>/version/<int:version_id>/pdf/",
        views.download_version_pdf_view,
        name="download_version_pdf",
    ),
    path("export/progress.csv", views.export_progress_csv_view, name="export_progress_csv"),
]

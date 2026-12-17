import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User

from .models import ActivityLog, ReviewFeedback, Submission


class ReviewWorkflowTests(TestCase):
    def setUp(self):
        self.media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_dir, ignore_errors=True)

        self.coordinator = User.objects.create_user(
            email="coord@sanskrit.ac.in",
            full_name="Coordinator",
            password="Password#123",
            role=User.Role.COORDINATOR,
            must_set_password=False,
        )
        self.teacher = User.objects.create_user(
            email="teacher@sanskrit.ac.in",
            full_name="Prof. Acharya",
            password="Password#123",
            role=User.Role.TEACHER,
            must_set_password=False,
        )
        self.student = User.objects.create_user(
            email="student@sanskrit.ac.in",
            full_name="Vidya Scholar",
            enrollment_id="CSU2025020",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )

    def _pdf(self, name="paper.pdf"):
        return SimpleUploadedFile(name, b"%PDF-1.4\n%test pdf content\n%%EOF", content_type="application/pdf")

    def test_full_submission_review_and_revision_lifecycle(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            # 1. Student submits v1
            self.client.force_login(self.student)
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Paninian Grammar in Computational Linguistics",
                    "iks_domain": "Vyakarana",
                    "abstract": "Study of Ashtadhyayi rules.",
                    "pdf_file": self._pdf("v1.pdf"),
                },
            )
            submission = Submission.objects.get()
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[submission.pk]))
            self.assertEqual(submission.versions.count(), 1)
            self.assertEqual(submission.latest_version.version_number, 1)

            # 2. Coordinator assigns teacher (single-blind)
            self.client.force_login(self.coordinator)
            resp = self.client.post(
                reverse("reviews:assign_reviewers", args=[submission.pk]),
                {
                    "assigned_teachers": [self.teacher.id],
                    "review_visibility": Submission.Visibility.SINGLE_BLIND,
                    "status": Submission.Status.UNDER_REVIEW,
                },
            )
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[submission.pk]))
            submission.refresh_from_db()
            self.assertEqual(submission.status, Submission.Status.UNDER_REVIEW)

            # 3. Teacher submits review requesting minor revisions + confidential note
            self.client.force_login(self.teacher)
            resp = self.client.post(
                reverse("reviews:submit_review", args=[submission.pk]),
                {
                    "recommendation": ReviewFeedback.Recommendation.MINOR_REVISIONS,
                    "methodology_score": 4,
                    "iks_sources_score": 5,
                    "clarity_score": 4,
                    "comments_for_student": "Please cite Kashika Vritti on page 3.",
                    "confidential_notes_for_coordinator": "Strong draft, ready after citation fix.",
                },
            )
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[submission.pk]))
            submission.refresh_from_db()
            self.assertEqual(submission.status, Submission.Status.REVISIONS_REQUESTED)

            # 4. Student views detail: sees "Reviewer 1" (not Prof. Acharya), does NOT see confidential note
            self.client.force_login(self.student)
            detail = self.client.get(reverse("reviews:submission_detail", args=[submission.pk]))
            self.assertContains(detail, "Reviewer 1")
            self.assertNotContains(detail, "Prof. Acharya")
            self.assertNotContains(detail, "Strong draft, ready after citation fix.")
            self.assertContains(detail, "Please cite Kashika Vritti on page 3.")

            # 5. Student uploads v2
            resp = self.client.post(
                reverse("reviews:upload_revision", args=[submission.pk]),
                {
                    "pdf_file": self._pdf("v2.pdf"),
                    "response_to_reviewers": "Added Kashika Vritti citation on page 3.",
                },
            )
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[submission.pk]))
            submission.refresh_from_db()
            self.assertEqual(submission.status, Submission.Status.RESUBMITTED)
            self.assertEqual(submission.latest_version.version_number, 2)
            self.assertGreaterEqual(ActivityLog.objects.filter(submission=submission).count(), 4)

    def test_inline_portal_comments_visibility_and_single_blind(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Nyaya Epistemology",
                    "iks_domain": "Nyaya",
                    "abstract": "Pramana analysis.",
                    "pdf_file": self._pdf("nyaya.pdf"),
                },
            )
            submission = Submission.objects.get()
            submission.assigned_teachers.add(self.teacher)
            submission.status = Submission.Status.UNDER_REVIEW
            submission.save()

            # Teacher posts a public comment and an internal faculty-only comment
            self.client.force_login(self.teacher)
            self.client.post(
                reverse("reviews:add_comment", args=[submission.pk]),
                {"page_ref": "p. 2", "body": "Clarify Nyaya Sutra 1.1.4.", "is_internal": False},
            )
            self.client.post(
                reverse("reviews:add_comment", args=[submission.pk]),
                {"page_ref": "p. 5", "body": "Internal note for coordinator.", "is_internal": True},
            )

            # Student sees public comment (masked as Reviewer 1), does NOT see internal note or Prof. Acharya
            self.client.force_login(self.student)
            detail = self.client.get(reverse("reviews:submission_detail", args=[submission.pk]))
            self.assertContains(detail, "Clarify Nyaya Sutra 1.1.4.")
            self.assertContains(detail, "Reviewer 1")
            self.assertNotContains(detail, "Prof. Acharya")
            self.assertNotContains(detail, "Internal note for coordinator.")

    def test_strict_pdf_validation_and_coordinator_csv_export(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            # Reject fake PDF (non-%PDF- header)
            self.client.force_login(self.student)
            bad_pdf = SimpleUploadedFile("fake.pdf", b"not a real pdf", content_type="application/pdf")
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Fake PDF Test",
                    "iks_domain": "Yoga",
                    "abstract": "Testing header validation.",
                    "pdf_file": bad_pdf,
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(Submission.objects.count(), 0)

            # Create valid submission
            self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Yoga Sutras Study",
                    "iks_domain": "Yoga",
                    "abstract": "Valid PDF.",
                    "pdf_file": self._pdf("yoga.pdf"),
                },
            )
            self.assertEqual(Submission.objects.count(), 1)

            # Student cannot export coordinator CSV
            resp = self.client.get(reverse("reviews:export_progress_csv"))
            self.assertEqual(resp.status_code, 403)

            # Coordinator can export progress CSV
            self.client.force_login(self.coordinator)
            resp = self.client.get(reverse("reviews:export_progress_csv"))
            self.assertEqual(resp.status_code, 200)
            self.assertIn("text/csv", resp["Content-Type"])
            body = resp.content.decode("utf-8-sig")
            self.assertIn("Yoga Sutras Study", body)
            self.assertIn("CSU2025020", body)

    def test_optional_google_docs_link_on_submission(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            # Non-Google-Docs URL should be rejected
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Bad Link Test",
                    "iks_domain": "Vedanta",
                    "abstract": "Testing URL validation.",
                    "pdf_file": self._pdf("vedanta.pdf"),
                    "google_docs_url": "https://example.com/not-a-doc",
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(Submission.objects.count(), 0)

            # Valid Google Docs URL should succeed and render Open Google Doc button
            doc_url = "https://docs.google.com/document/d/abc123/edit"
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Vedanta Manuscript",
                    "iks_domain": "Vedanta",
                    "abstract": "With Google Docs link.",
                    "pdf_file": self._pdf("vedanta.pdf"),
                    "google_docs_url": doc_url,
                },
            )
            sub = Submission.objects.get()
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[sub.pk]))
            detail = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertContains(detail, doc_url)
            self.assertContains(detail, "Open Google Doc")

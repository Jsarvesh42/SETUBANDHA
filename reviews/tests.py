import io
import json
import shutil
import tempfile
import zipfile

from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User

from .models import ActivityLog, PdfAnnotation, PortalNotification, ReviewFeedback, Submission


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

    def _docx(self, name="paper.docx", text="Ashtadhyayi grammatical study"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/word/document.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                "</Types>",
            )
            zf.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                'Target="word/document.xml"/>'
                "</Relationships>",
            )
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
            )
        return SimpleUploadedFile(
            name,
            buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

    def _doc(self, name="legacy.doc"):
        return SimpleUploadedFile(
            name,
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64,
            content_type="application/msword",
        )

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

            # 3. Teacher submits decision "Needs Revision" -> goes to BOTH Scholar and Admin immediately
            self.client.force_login(self.teacher)
            teacher_detail = self.client.get(reverse("reviews:submission_detail", args=[submission.pk]))
            self.assertContains(teacher_detail, "Auto-Highlight")
            self.assertContains(teacher_detail, "Pin Comment")
            mail.outbox.clear()
            resp = self.client.post(
                reverse("reviews:submit_review", args=[submission.pk]),
                {"recommendation": ReviewFeedback.Recommendation.NEEDS_REVIEW},
            )
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[submission.pk]))
            submission.refresh_from_db()
            self.assertEqual(submission.status, Submission.Status.REVISIONS_REQUESTED)
            # Both student and coordinator were emailed
            self.assertTrue(any(self.student.email in m.to for m in mail.outbox))
            self.assertTrue(any(self.coordinator.email in m.to for m in mail.outbox))

            # Admin also sees "Needs Revision (Reviewer)" badge on dashboard
            self.client.force_login(self.coordinator)
            admin_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(admin_dash, "Needs Revision (Reviewer)")

            # 4. Student views detail: sees "Reviewer 1" (not Prof. Acharya) and "Needs Revision"
            self.client.force_login(self.student)
            detail = self.client.get(reverse("reviews:submission_detail", args=[submission.pk]))
            self.assertContains(detail, "Reviewer 1")
            self.assertContains(detail, "Needs Revision")
            self.assertNotContains(detail, "Prof. Acharya")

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

    def test_pdf_annotations_crud_replies_resolve_and_single_blind(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Advaita Vedanta Commentary",
                    "iks_domain": "Vedanta",
                    "abstract": "Textual analysis.",
                    "pdf_file": self._pdf("vedanta.pdf"),
                },
            )
            sub = Submission.objects.get()
            sub.assigned_teachers.add(self.teacher)
            sub.review_visibility = Submission.Visibility.SINGLE_BLIND
            sub.status = Submission.Status.UNDER_REVIEW
            sub.save()
            v1 = sub.latest_version

            list_url = reverse("reviews:version_annotations_api", args=[sub.pk, v1.id])

            # 1. Teacher creates a public highlight + comment and a faculty-only pin
            self.client.force_login(self.teacher)
            resp = self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "highlight",
                        "color": "blue",
                        "page_number": 1,
                        "selected_text": "Brahma Sutra Bhashya 1.1.1",
                        "rects": [{"x": 0.1, "y": 0.2, "w": 0.4, "h": 0.03}],
                        "body": "Please add edition and page citation.",
                        "is_internal": False,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(resp.status_code, 201)
            pub_id = resp.json()["annotation"]["id"]

            # Pin with empty body is rejected
            bad_pin = self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "red",
                        "page_number": 1,
                        "rects": [{"x": 0.5, "y": 0.5, "w": 0, "h": 0}],
                        "body": "",
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(bad_pin.status_code, 400)

            # Faculty-only internal pin succeeds
            resp_int = self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "red",
                        "page_number": 1,
                        "rects": [{"x": 0.5, "y": 0.5, "w": 0, "h": 0}],
                        "body": "Internal check for coordinator only.",
                        "is_internal": True,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(resp_int.status_code, 201)
            internal_id = resp_int.json()["annotation"]["id"]

            # 2. Student lists annotations: sees only public highlight masked as Reviewer 1
            self.client.force_login(self.student)
            get_resp = self.client.get(list_url)
            self.assertEqual(get_resp.status_code, 200)
            anns = get_resp.json()["annotations"]
            self.assertEqual(len(anns), 1)
            self.assertEqual(anns[0]["id"], pub_id)
            self.assertEqual(anns[0]["author_label"], "Reviewer 1")
            self.assertNotIn("Prof. Acharya", json.dumps(anns))
            self.assertFalse(anns[0]["can_delete"])

            # Student cannot access or reply to internal annotation
            internal_detail = reverse("reviews:annotation_detail_api", args=[sub.pk, internal_id])
            internal_reply = reverse("reviews:annotation_reply_api", args=[sub.pk, internal_id])
            self.assertEqual(
                self.client.patch(
                    internal_detail,
                    data=json.dumps({"is_resolved": True}),
                    content_type="application/json",
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    internal_reply,
                    data=json.dumps({"body": "Trying to reply"}),
                    content_type="application/json",
                ).status_code,
                403,
            )

            # Audit trail on detail page hides internal annotation entry from student
            detail_resp = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertNotContains(detail_resp, "Internal check for coordinator only.")
            self.assertNotContains(detail_resp, "Prof. Acharya")

            # 3. Student replies to and resolves the public highlight, but cannot delete teacher's highlight
            pub_reply_url = reverse("reviews:annotation_reply_api", args=[sub.pk, pub_id])
            reply_resp = self.client.post(
                pub_reply_url,
                data=json.dumps({"body": "Added Motilal Banarsidass edition reference."}),
                content_type="application/json",
            )
            self.assertEqual(reply_resp.status_code, 201)
            self.assertEqual(len(reply_resp.json()["annotation"]["replies"]), 1)

            pub_detail_url = reverse("reviews:annotation_detail_api", args=[sub.pk, pub_id])
            resolve_resp = self.client.patch(
                pub_detail_url,
                data=json.dumps({"is_resolved": True}),
                content_type="application/json",
            )
            self.assertEqual(resolve_resp.status_code, 200)
            self.assertTrue(resolve_resp.json()["annotation"]["is_resolved"])

            self.assertEqual(self.client.delete(pub_detail_url).status_code, 403)

            # Student attempting is_internal=True gets forced to False
            stu_ann = self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "underline",
                        "color": "green",
                        "page_number": 1,
                        "rects": [{"x": 0.2, "y": 0.3, "w": 0.3, "h": 0.02}],
                        "selected_text": "Key sutra",
                        "body": "",
                        "is_internal": True,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(stu_ann.status_code, 201)
            self.assertFalse(stu_ann.json()["annotation"]["is_internal"])

            # 4. Coordinator sees both annotations and real teacher name, and can delete
            self.client.force_login(self.coordinator)
            coord_get = self.client.get(list_url)
            self.assertEqual(len(coord_get.json()["annotations"]), 3)
            self.assertIn("Prof. Acharya", json.dumps(coord_get.json()))
            del_resp = self.client.delete(pub_detail_url)
            self.assertEqual(del_resp.status_code, 200)
            self.assertEqual(PdfAnnotation.objects.filter(submission=sub).count(), 2)

    def test_grantha_submission_coordinator_email_and_dashboard_filter(self):
        with override_settings(
            MEDIA_ROOT=self.media_dir,
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        ):
            mail.outbox.clear()
            self.client.force_login(self.student)
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "submission_type": Submission.SubmissionType.GRANTHA,
                    "title": "Laghu Siddhanta Kaumudi Critical Edition",
                    "iks_domain": "Vyakarana",
                    "abstract": "Annotated edition.",
                    "pdf_file": self._pdf("grantha.pdf"),
                },
            )
            sub = Submission.objects.get()
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertEqual(sub.submission_type, Submission.SubmissionType.GRANTHA)

            # Coordinator received submission email notification; redundant student upload confirmation email is off by default
            self.assertTrue(any(self.coordinator.email in m.to for m in mail.outbox))
            self.assertTrue(any("Grantha" in m.subject for m in mail.outbox))
            self.assertTrue(any(reverse("reviews:submission_detail", args=[sub.pk]) in m.body for m in mail.outbox))
            self.assertTrue(any(reverse("reviews:assign_reviewers", args=[sub.pk]) in m.body for m in mail.outbox))
            self.assertFalse(
                any(self.student.email in m.to and "Upload Confirmed" in m.subject for m in mail.outbox)
            )

            # Coordinator dashboard shows Unassigned + Grantha badge, filters by type, and has no Submit/Revise buttons
            self.client.force_login(self.coordinator)
            dash = self.client.get(reverse("reviews:dashboard") + "?type=grantha")
            self.assertContains(dash, "Laghu Siddhanta Kaumudi Critical Edition")
            self.assertContains(dash, "Grantha")
            self.assertContains(dash, "Unassigned")
            self.assertNotContains(dash, "+ New Submission")
            self.assertEqual(self.client.get(reverse("reviews:submission_create")).status_code, 403)
            self.assertEqual(self.client.get(reverse("reviews:upload_revision", args=[sub.pk])).status_code, 403)

            dash_rp = self.client.get(reverse("reviews:dashboard") + "?type=research_paper")
            self.assertNotContains(dash_rp, "Laghu Siddhanta Kaumudi Critical Edition")

            # CSV export includes Type column
            csv_resp = self.client.get(reverse("reviews:export_progress_csv"))
            self.assertIn("Grantha", csv_resp.content.decode("utf-8-sig"))

    def test_multi_reviewer_guard_duplicate_update_and_finalized_revision_lock(self):
        teacher2 = User.objects.create_user(
            email="teacher2@sanskrit.ac.in",
            full_name="Dr. Shastri",
            password="Password#123",
            role=User.Role.TEACHER,
            must_set_password=False,
        )
        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {
                    "submission_type": Submission.SubmissionType.RESEARCH_PAPER,
                    "title": "Mimamsa Hermeneutics",
                    "iks_domain": "Mimamsa",
                    "abstract": "Rules of interpretation.",
                    "pdf_file": self._pdf("mimamsa.pdf"),
                },
            )
            sub = Submission.objects.get()
            sub.assigned_teachers.set([self.teacher, teacher2])
            sub.status = Submission.Status.UNDER_REVIEW
            sub.save()

            # Teacher 1 approves -> must NOT prematurely approve while Teacher 2 is pending
            self.client.force_login(self.teacher)
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.APPROVE},
            )
            sub.refresh_from_db()
            self.assertEqual(sub.status, Submission.Status.UNDER_REVIEW)
            self.assertEqual(ReviewFeedback.objects.filter(submission=sub).count(), 1)

            # Re-submitting by Teacher 1 updates existing v1 decision instead of creating a duplicate
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.APPROVE},
            )
            self.assertEqual(ReviewFeedback.objects.filter(submission=sub).count(), 1)

            # Coordinator dashboard shows "1/2 Approved by Reviewers" and "Reviews: 1/2"
            self.client.force_login(self.coordinator)
            dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(dash, "1/2 Approved by Reviewers")
            self.assertContains(dash, "Reviews: 1/2")

            # Teacher 2 selects Needs Revision -> sent to BOTH Scholar and Admin, status becomes REVISIONS_REQUESTED
            mail.outbox.clear()
            self.client.force_login(teacher2)
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.NEEDS_REVIEW},
            )
            sub.refresh_from_db()
            self.assertEqual(sub.status, Submission.Status.REVISIONS_REQUESTED)
            self.assertTrue(any(self.coordinator.email in m.to for m in mail.outbox))
            self.assertTrue(
                any(
                    self.student.email in m.to
                    and reverse("reviews:submission_detail", args=[sub.pk]) in m.body
                    and reverse("reviews:upload_revision", args=[sub.pk]) in m.body
                    for m in mail.outbox
                )
            )

            self.client.force_login(self.coordinator)
            dash_split = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(dash_split, "1/2 Approved by Reviewers")
            self.assertContains(dash_split, "1/2 Needs Revision")

            # Teacher 2 changes decision to Approved -> tally updates live to 2/2 Approved by Reviewers & status returns to UNDER_REVIEW
            self.client.force_login(teacher2)
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.APPROVE},
            )
            sub.refresh_from_db()
            self.assertEqual(sub.status, Submission.Status.UNDER_REVIEW)
            self.client.force_login(self.coordinator)
            dash_both = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(dash_both, "2/2 Approved by Reviewers")
            self.assertNotContains(dash_both, "1/2 Needs Revision")

            # Coordinator issues final Needs Revision -> status moves to REVISIONS_REQUESTED
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.NEEDS_REVIEW},
            )
            sub.refresh_from_db()
            self.assertEqual(sub.status, Submission.Status.REVISIONS_REQUESTED)

            # Scholar sees masked reviewer decision on the revision upload page
            self.client.force_login(self.student)
            rev_page = self.client.get(reverse("reviews:upload_revision", args=[sub.pk]))
            self.assertEqual(rev_page.status_code, 200)
            self.assertContains(rev_page, "Needs Revision")
            self.assertNotContains(rev_page, "Dr. Shastri")

            # Scholar uploads v2 -> assigned reviewers, coordinator, AND student all get notified with role links
            mail.outbox.clear()
            self.client.post(
                reverse("reviews:upload_revision", args=[sub.pk]),
                {
                    "pdf_file": self._pdf("mimamsa_v2.pdf"),
                    "response_to_reviewers": "Added Sabara Bhashya quote on p. 2.",
                },
            )
            self.assertTrue(
                any(self.teacher.email in m.to and "?v=2&as=teacher" in m.body for m in mail.outbox)
            )
            self.assertTrue(
                any(self.coordinator.email in m.to and "?v=2&as=coordinator" in m.body for m in mail.outbox)
            )
            self.assertFalse(
                any(self.student.email in m.to and "Upload Confirmed" in m.subject for m in mail.outbox)
            )
            # Assigned teacher sees Pending v2 in their Needs Action queue and can submit a fresh v2 decision
            self.client.force_login(self.teacher)
            t_dash = self.client.get(reverse("reviews:dashboard") + "?needs_action=1")
            self.assertContains(t_dash, "Mimamsa Hermeneutics")
            self.assertContains(t_dash, "Pending v2")
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.APPROVE},
            )
            self.assertEqual(ReviewFeedback.objects.filter(submission=sub, reviewer=self.teacher).count(), 2)

            # Coordinator approves submission -> student receives neutral Submission Approved email
            mail.outbox.clear()
            self.client.force_login(self.coordinator)
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.APPROVE},
            )
            sub.refresh_from_db()
            self.assertEqual(sub.status, Submission.Status.APPROVED)
            self.assertTrue(
                any(
                    self.student.email in m.to
                    and "Submission Approved" in m.subject
                    and "Congratulations" not in m.subject
                    and "Congratulations" not in m.body
                    and "approved" in m.body.lower()
                    for m in mail.outbox
                )
            )
            self.client.force_login(self.teacher)
            self.assertEqual(self.client.get(reverse("reviews:submit_review", args=[sub.pk])).status_code, 403)

            # Approved paper moves out of Active Queue into the separate Approved tab for Admin & Teacher
            for staff_user in (self.coordinator, self.teacher):
                self.client.force_login(staff_user)
                active_dash = self.client.get(reverse("reviews:dashboard"))
                self.assertNotContains(active_dash, "Mimamsa Hermeneutics")
                approved_dash = self.client.get(reverse("reviews:dashboard") + "?tab=approved")
                self.assertContains(approved_dash, "Mimamsa Hermeneutics")

            self.client.force_login(self.student)
            self.assertEqual(self.client.get(reverse("reviews:upload_revision", args=[sub.pk])).status_code, 403)
            detail_resp = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertNotContains(detail_resp, "+ Upload Revision")

    def test_docx_and_doc_upload_validation_preview_and_download(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)

            # Reject fake .docx and fake .doc files
            bad_docx = SimpleUploadedFile("fake.docx", b"not a zip file")
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {"title": "Bad DOCX", "pdf_file": bad_docx},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(Submission.objects.count(), 0)

            bad_doc = SimpleUploadedFile("fake.doc", b"not ole2")
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {"title": "Bad DOC", "pdf_file": bad_doc},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(Submission.objects.count(), 0)

            # Genuine .docx upload renders mammoth HTML highlight preview + downloads as .docx
            resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "submission_type": Submission.SubmissionType.RESEARCH_PAPER,
                    "title": "Word Manuscript Study",
                    "iks_domain": "Vyakarana",
                    "abstract": "Uploaded in Word format.",
                    "pdf_file": self._docx("manuscript.docx", text="Panini Sutra 1.1.1 Vriddhiradaic"),
                },
            )
            sub = Submission.objects.get()
            self.assertRedirects(resp, reverse("reviews:submission_detail", args=[sub.pk]))
            v1 = sub.latest_version
            self.assertEqual(v1.file_ext, ".docx")
            self.assertEqual(v1.file_format_label, "DOCX")

            detail = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertContains(detail, 'data-viewer-mode="docx-html"')
            self.assertContains(detail, "Panini Sutra 1.1.1 Vriddhiradaic")
            self.assertContains(detail, "Download v1 (DOCX)")

            dl = self.client.get(reverse("reviews:download_version_pdf", args=[sub.pk, v1.id]) + "?download=1")
            self.assertEqual(dl.status_code, 200)
            self.assertIn("wordprocessingml.document", dl["Content-Type"])
            self.assertIn(".docx", dl["Content-Disposition"])

            # Upload .doc revision (v2) + attach preview_pdf -> inline serves PDF, download serves original .doc
            resp_v2 = self.client.post(
                reverse("reviews:upload_revision", args=[sub.pk]),
                {
                    "pdf_file": self._doc("revised.doc"),
                    "response_to_reviewers": "Uploaded legacy .doc revision.",
                },
            )
            self.assertRedirects(resp_v2, reverse("reviews:submission_detail", args=[sub.pk]))
            v2 = sub.latest_version
            self.assertEqual(v2.version_number, 2)
            self.assertEqual(v2.file_ext, ".doc")

            v2.preview_pdf.save("v2_preview.pdf", ContentFile(b"%PDF-1.4\n%preview\n%%EOF"), save=True)
            inline_resp = self.client.get(reverse("reviews:download_version_pdf", args=[sub.pk, v2.id]))
            self.assertEqual(inline_resp["Content-Type"], "application/pdf")
            self.assertIn("inline", inline_resp["Content-Disposition"])

            dl_doc = self.client.get(reverse("reviews:download_version_pdf", args=[sub.pk, v2.id]) + "?download=1")
            self.assertEqual(dl_doc["Content-Type"], "application/msword")
            self.assertIn(".doc", dl_doc["Content-Disposition"])

    def test_ongoing_review_badge_on_admin_and_teacher_dashboards(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Sankhya Karika Study",
                    "iks_domain": "Sankhya",
                    "abstract": "Draft.",
                    "pdf_file": self._pdf("sankhya.pdf"),
                },
            )
            sub = Submission.objects.get()
            sub.assigned_teachers.add(self.teacher)
            sub.status = Submission.Status.UNDER_REVIEW
            sub.save()
            v1 = sub.latest_version

            # Before commenting, no Ongoing Review badge
            self.client.force_login(self.teacher)
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Ongoing Review")

            # Teacher adds a pinned comment (saved immediately) and leaves without submitting decision
            list_url = reverse("reviews:version_annotations_api", args=[sub.pk, v1.id])
            self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "yellow",
                        "page_number": 1,
                        "rects": [{"x": 0.4, "y": 0.3, "w": 0, "h": 0}],
                        "body": "Check Karika 9 reference.",
                    }
                ),
                content_type="application/json",
            )

            # Both Teacher and Coordinator dashboards show Ongoing Review badge
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Ongoing Review")
            self.client.force_login(self.coordinator)
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Ongoing Review")

            # Once Teacher submits final decision, Ongoing Review badge clears
            self.client.force_login(self.teacher)
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.NEEDS_REVIEW},
            )
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Ongoing Review")
            self.client.force_login(self.coordinator)
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Ongoing Review")

            # After Needs Revision, Teacher can still add more highlights/comments -> Student gets 1 throttled update email
            mail.outbox.clear()
            self.client.force_login(self.teacher)
            # Faculty-only note must NOT email the student
            self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "red",
                        "page_number": 1,
                        "rects": [{"x": 0.2, "y": 0.2, "w": 0, "h": 0}],
                        "body": "Internal only after decision.",
                        "is_internal": True,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(len(mail.outbox), 0)

            # Public follow-up highlight emails the student once; immediate second highlight is throttled
            self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "blue",
                        "page_number": 1,
                        "rects": [{"x": 0.5, "y": 0.6, "w": 0, "h": 0}],
                        "body": "Also check Karika 12 citation.",
                    }
                ),
                content_type="application/json",
            )
            self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "yellow",
                        "page_number": 1,
                        "rects": [{"x": 0.6, "y": 0.7, "w": 0, "h": 0}],
                        "body": "And tighten abstract wording.",
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(len(mail.outbox), 0)
            self.assertTrue(
                PortalNotification.objects.filter(
                    recipient=self.student,
                    title="Updated Comments on v1",
                ).exists()
            )

            # Opt-in env toggles still send upload confirmation and comment-update emails when enabled
            from .notifications import notify_student_comments_updated, notify_student_upload_confirmed

            with override_settings(EMAIL_SEND_COMMENT_UPDATE_EMAILS=True):
                notify_student_comments_updated(sub, v1)
            self.assertEqual(len(mail.outbox), 1)
            self.assertEqual(mail.outbox[0].to, [self.student.email])
            self.assertIn("Updated Comments", mail.outbox[0].subject)

            mail.outbox.clear()
            with override_settings(EMAIL_SEND_UPLOAD_CONFIRMATIONS=True):
                notify_student_upload_confirmed(sub, v1)
            self.assertEqual(len(mail.outbox), 1)
            self.assertEqual(mail.outbox[0].to, [self.student.email])
            self.assertIn("Upload Confirmed (v1)", mail.outbox[0].subject)

            # Student immediately sees the newly added comments on the revision upload screen too
            self.client.force_login(self.student)
            rev_screen = self.client.get(reverse("reviews:upload_revision", args=[sub.pk]))
            self.assertContains(rev_screen, "Also check Karika 12 citation.")
            self.assertContains(rev_screen, "And tighten abstract wording.")
            self.assertNotContains(rev_screen, "Internal only after decision.")

    def test_annotated_pdf_and_docx_exports_respect_single_blind_and_internal_notes(self):
        from pypdf import PdfReader, PdfWriter

        # Helper: genuine single-page PDF bytes
        w = PdfWriter()
        w.add_blank_page(width=612, height=792)
        pdf_buf = io.BytesIO()
        w.write(pdf_buf)
        real_pdf = SimpleUploadedFile("real.pdf", pdf_buf.getvalue(), content_type="application/pdf")

        # Helper: multi-paragraph genuine DOCX bytes
        docx_buf = io.BytesIO()
        with zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(
                "[Content_Types].xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                '<Override PartName="/word/document.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                "</Types>",
            )
            zf.writestr(
                "_rels/.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                'Target="word/document.xml"/>'
                "</Relationships>",
            )
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body>"
                "<w:p><w:r><w:t>Introduction to Mimamsa philosophy.</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>Sabara Bhashya explains dharma systematically.</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>Conclusion summarizing Vedic hermeneutics.</w:t></w:r></w:p>"
                "</w:body></w:document>",
            )
        real_docx = SimpleUploadedFile(
            "multi.docx",
            docx_buf.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )

        with override_settings(MEDIA_ROOT=self.media_dir):
            # 1. PDF submission + Highlight + Pin + Faculty-Only Pin + Reply
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {"title": "Export PDF Test", "pdf_file": real_pdf},
            )
            sub_pdf = Submission.objects.get(title="Export PDF Test")
            sub_pdf.assigned_teachers.add(self.teacher)
            sub_pdf.review_visibility = Submission.Visibility.SINGLE_BLIND
            sub_pdf.save()
            v1 = sub_pdf.latest_version

            self.client.force_login(self.teacher)
            ann_url = reverse("reviews:version_annotations_api", args=[sub_pdf.pk, v1.id])
            r_hl = self.client.post(
                ann_url,
                data=json.dumps(
                    {
                        "annotation_type": "highlight",
                        "color": "yellow",
                        "page_number": 1,
                        "selected_text": "Key Sanskrit passage",
                        "rects": [{"x": 0.1, "y": 0.2, "w": 0.4, "h": 0.03}],
                        "body": "Add translation here.",
                    }
                ),
                content_type="application/json",
            )
            hl_id = r_hl.json()["annotation"]["id"]
            self.client.post(
                reverse("reviews:annotation_reply_api", args=[sub_pdf.pk, hl_id]),
                data=json.dumps({"body": "Will cite original verse."}),
                content_type="application/json",
            )
            self.client.post(
                ann_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "blue",
                        "page_number": 1,
                        "rects": [{"x": 0.6, "y": 0.5, "w": 0, "h": 0}],
                        "body": "Check diagram alignment.",
                    }
                ),
                content_type="application/json",
            )
            self.client.post(
                ann_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "red",
                        "page_number": 1,
                        "rects": [{"x": 0.5, "y": 0.7, "w": 0, "h": 0}],
                        "body": "Secret faculty remark.",
                        "is_internal": True,
                    }
                ),
                content_type="application/json",
            )

            export_url = reverse("reviews:export_annotated_version", args=[sub_pdf.pk, v1.id])

            # Student downloads commented PDF: 2 native Acrobat annotations, Reviewer 1 masked, no internal note
            self.client.force_login(self.student)
            stu_pdf_resp = self.client.get(export_url + "?format=pdf")
            self.assertEqual(stu_pdf_resp.status_code, 200)
            self.assertEqual(stu_pdf_resp["Content-Type"], "application/pdf")
            reader = PdfReader(io.BytesIO(stu_pdf_resp.content))
            annots = [a.get_object() for a in reader.pages[0]["/Annots"]]
            self.assertEqual(len(annots), 2)
            subtypes = {str(a["/Subtype"]) for a in annots}
            self.assertEqual(subtypes, {"/Highlight", "/Text"})
            all_authors = [str(a["/T"]) for a in annots]
            all_contents = "\n".join(str(a["/Contents"]) for a in annots)
            self.assertTrue(all(t == "Reviewer 1" for t in all_authors))
            self.assertNotIn("Prof. Acharya", all_contents)
            self.assertNotIn("Secret faculty remark.", all_contents)
            self.assertIn("Add translation here.", all_contents)
            self.assertIn("Will cite original verse.", all_contents)

            # Coordinator downloads commented PDF: sees all 3 annotations including faculty remark
            self.client.force_login(self.coordinator)
            coord_pdf_resp = self.client.get(export_url + "?format=pdf")
            reader_c = PdfReader(io.BytesIO(coord_pdf_resp.content))
            self.assertEqual(len(reader_c.pages[0]["/Annots"]), 3)

            # Student can also export a PDF submission as a commented DOCX (for Word / Google Docs)
            self.client.force_login(self.student)
            pdf_as_docx = self.client.get(export_url + "?format=docx")
            self.assertEqual(pdf_as_docx.status_code, 200)
            self.assertIn("wordprocessingml.document", pdf_as_docx["Content-Type"])
            with zipfile.ZipFile(io.BytesIO(pdf_as_docx.content), "r") as zf_p:
                self.assertIn("word/comments.xml", zf_p.namelist())
                c_xml = zf_p.read("word/comments.xml").decode("utf-8")
                self.assertIn("Add translation here.", c_xml)
                self.assertNotIn("Secret faculty remark.", c_xml)

            # 2. DOCX submission + highlight + nearest-text pin + fallback pin + internal pin
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {"title": "Export DOCX Test", "pdf_file": real_docx},
            )
            sub_docx = Submission.objects.get(title="Export DOCX Test")
            sub_docx.assigned_teachers.add(self.teacher)
            sub_docx.review_visibility = Submission.Visibility.SINGLE_BLIND
            sub_docx.save()
            vd1 = sub_docx.latest_version

            self.client.force_login(self.teacher)
            ann_d_url = reverse("reviews:version_annotations_api", args=[sub_docx.pk, vd1.id])
            self.client.post(
                ann_d_url,
                data=json.dumps(
                    {
                        "annotation_type": "highlight",
                        "color": "yellow",
                        "page_number": 1,
                        "selected_text": "Sabara Bhashya explains dharma",
                        "rects": [{"x": 0.1, "y": 0.3, "w": 0.5, "h": 0.03}],
                        "body": "Expand on Sabara's definition.",
                    }
                ),
                content_type="application/json",
            )
            self.client.post(
                ann_d_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "blue",
                        "page_number": 1,
                        "selected_text": "Conclusion summarizing Vedic hermeneutics.",
                        "rects": [{"x": 0.2, "y": 0.8, "w": 0, "h": 0}],
                        "body": "Strengthen conclusion.",
                    }
                ),
                content_type="application/json",
            )
            self.client.post(
                ann_d_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "green",
                        "page_number": 1,
                        "selected_text": "",
                        "rects": [{"x": 0.5, "y": 0.1, "w": 0, "h": 0}],
                        "body": "General pin via proportional fallback.",
                    }
                ),
                content_type="application/json",
            )
            self.client.post(
                ann_d_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "red",
                        "page_number": 1,
                        "rects": [{"x": 0.5, "y": 0.5, "w": 0, "h": 0}],
                        "body": "Hidden internal docx note.",
                        "is_internal": True,
                    }
                ),
                content_type="application/json",
            )

            # Student downloads commented DOCX: valid OOXML with word/comments.xml, 3 comments, Reviewer 1 masked
            self.client.force_login(self.student)
            export_d_url = reverse("reviews:export_annotated_version", args=[sub_docx.pk, vd1.id])
            stu_docx_resp = self.client.get(export_d_url + "?format=docx")
            self.assertEqual(stu_docx_resp.status_code, 200)
            self.assertIn("wordprocessingml.document", stu_docx_resp["Content-Type"])

            with zipfile.ZipFile(io.BytesIO(stu_docx_resp.content), "r") as zf:
                self.assertIn("word/comments.xml", zf.namelist())
                comments_xml = zf.read("word/comments.xml").decode("utf-8")
                doc_xml = zf.read("word/document.xml").decode("utf-8")
                ct_xml = zf.read("[Content_Types].xml").decode("utf-8")
                rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")

            self.assertIn("/word/comments.xml", ct_xml)
            self.assertIn("comments.xml", rels_xml)
            self.assertIn("Expand on Sabara", comments_xml)
            self.assertIn("Strengthen conclusion.", comments_xml)
            self.assertIn("General pin via proportional fallback.", comments_xml)
            self.assertIn('w:author="Reviewer 1"', comments_xml)
            self.assertNotIn("Prof. Acharya", comments_xml)
            self.assertNotIn("Hidden internal docx note.", comments_xml)
            self.assertIn("commentRangeStart", doc_xml)
            self.assertIn("commentReference", doc_xml)
            self.assertIn('w:val="yellow"', doc_xml)

    def test_dashboard_popup_alerts_for_all_roles_except_student_uploads(self):
        with override_settings(MEDIA_ROOT=self.media_dir):
            # 1. Student uploads v1 -> NO popup alert for student, YES popup alert for Coordinator
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {"title": "Popup Alert Study", "pdf_file": self._pdf("p1.pdf")},
            )
            sub = Submission.objects.get()
            self.assertEqual(PortalNotification.objects.filter(recipient=self.student).count(), 0)
            stu_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertNotContains(stu_dash, "portalAlertsContainer")

            self.client.force_login(self.coordinator)
            coord_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(coord_dash, "portalAlertsContainer")
            self.assertContains(coord_dash, "New Research Paper Submitted")

            # Dismiss coordinator alert via endpoint
            coord_notif = PortalNotification.objects.filter(recipient=self.coordinator, is_read=False).first()
            self.assertEqual(
                self.client.post(reverse("reviews:dismiss_notification", args=[coord_notif.id])).status_code,
                200,
            )
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "portalAlertsContainer")

            # 2. Coordinator assigns Teacher -> Teacher gets popup alert
            self.client.post(
                reverse("reviews:assign_reviewers", args=[sub.pk]),
                {
                    "assigned_teachers": [self.teacher.id],
                    "review_visibility": Submission.Visibility.SINGLE_BLIND,
                    "status": Submission.Status.UNDER_REVIEW,
                },
            )
            self.client.force_login(self.teacher)
            t_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(t_dash, "Assigned for Review")
            # Opening the submission auto-clears that submission's unread alert
            self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Assigned for Review")

            # 3. Teacher submits Needs Revision -> both Student and Coordinator get popup alerts
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.NEEDS_REVIEW},
            )
            self.client.force_login(self.student)
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Revision Requested (v1)")
            self.client.force_login(self.coordinator)
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Reviewer Decision: Needs Revision")

            # 4. Student uploads v2 -> still NO upload popup alert for student, YES for Teacher & Coordinator
            self.client.force_login(self.student)
            self.client.post(reverse("reviews:dismiss_all_notifications"))
            self.client.post(
                reverse("reviews:upload_revision", args=[sub.pk]),
                {"pdf_file": self._pdf("p2.pdf"), "response_to_reviewers": "Fixed."},
            )
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "portalAlertsContainer")

            self.client.force_login(self.teacher)
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Revision v2 Uploaded")

            # 5. Coordinator approves -> Student gets Congratulations popup alert
            self.client.force_login(self.coordinator)
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.APPROVE},
            )
            self.client.force_login(self.student)
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Congratulations! Submission Approved")

    def test_approved_paper_auto_archives_to_google_drive_and_streams_back(self):
        import base64
        import os
        from unittest.mock import patch
        from pypdf import PdfWriter

        # Build a valid 1-page PDF so both inline download and annotated PDF/DOCX exports work
        w = PdfWriter()
        w.add_blank_page(width=612, height=792)
        buf = io.BytesIO()
        w.write(buf)
        real_pdf_bytes = buf.getvalue()

        drive_store = {}
        upload_calls = []

        def fake_drive_post(payload, timeout=90):
            action = payload.get("action")
            if action == "upload_to_drive":
                fid = f"drive_file_{len(drive_store) + 1}"
                drive_store[fid] = base64.b64decode(payload["content_base64"])
                upload_calls.append(payload)
                return {"ok": True, "file_id": fid, "url": f"https://drive.google.com/file/d/{fid}/view"}
            if action == "download_from_drive":
                fid = payload["file_id"]
                return {"ok": True, "content_base64": base64.b64encode(drive_store[fid]).decode("ascii")}
            raise AssertionError(f"Unexpected action: {action}")

        with override_settings(
            MEDIA_ROOT=self.media_dir,
            DRIVE_WEBHOOK_URL="https://script.google.com/macros/s/test-drive/exec",
            DRIVE_WEBHOOK_SECRET="SETUBANDHA",
        ):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {
                    "submission_type": Submission.SubmissionType.RESEARCH_PAPER,
                    "title": "Vedanta Archive Test",
                    "pdf_file": SimpleUploadedFile("vedanta.pdf", real_pdf_bytes, content_type="application/pdf"),
                },
            )
            sub = Submission.objects.get()
            ver = sub.latest_version
            orig_local_path = ver.pdf_file.path
            self.assertTrue(os.path.isfile(orig_local_path))

            # 1. If Drive fails during approval -> approval succeeds & original file is NOT deleted
            self.client.force_login(self.coordinator)
            with patch("reviews.drive_archive._post_drive_webhook", side_effect=RuntimeError("Drive temporarily down")):
                self.client.post(
                    reverse("reviews:submit_review", args=[sub.pk]),
                    {"recommendation": ReviewFeedback.Recommendation.APPROVE},
                )
            sub.refresh_from_db()
            ver.refresh_from_db()
            self.assertEqual(sub.status, Submission.Status.APPROVED)
            self.assertEqual(ver.drive_file_id, "")
            self.assertTrue(os.path.isfile(orig_local_path))

            # Detail page offers Admin the manual retry button
            detail_before = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertContains(detail_before, "Move to Google Drive")

            # 2. Now Drive succeeds -> file moves to Google Drive and local/Neon file is reclaimed
            with patch("reviews.drive_archive._post_drive_webhook", side_effect=fake_drive_post):
                retry_resp = self.client.post(reverse("reviews:archive_submission_drive", args=[sub.pk]))
                self.assertEqual(retry_resp.status_code, 302)

            ver.refresh_from_db()
            self.assertEqual(ver.drive_file_id, "drive_file_1")
            self.assertEqual(ver.drive_file_url, "https://drive.google.com/file/d/drive_file_1/view")
            self.assertFalse(bool(ver.pdf_file and ver.pdf_file.name))
            self.assertFalse(os.path.isfile(orig_local_path))
            self.assertEqual(upload_calls[0]["folder_path"][0], "Setubandha Approved Papers")
            self.assertEqual(upload_calls[0]["folder_path"][1], "Research Papers")

            # 3. Portal detail badge, PDF download, and annotated PDF/DOCX exports still work via Drive!
            with patch("reviews.drive_archive._post_drive_webhook", side_effect=fake_drive_post):
                detail_after = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
                self.assertContains(detail_after, "Archived in Drive")
                self.assertNotContains(detail_after, "Move to Google Drive")

                dl = self.client.get(reverse("reviews:download_version_pdf", args=[sub.pk, ver.id]))
                self.assertEqual(dl.status_code, 200)
                self.assertEqual(b"".join(dl.streaming_content), real_pdf_bytes)

                exp_pdf = self.client.get(
                    reverse("reviews:export_annotated_version", args=[sub.pk, ver.id]) + "?format=pdf"
                )
                self.assertEqual(exp_pdf.status_code, 200)
                self.assertTrue(exp_pdf.content.startswith(b"%PDF-"))

                exp_docx = self.client.get(
                    reverse("reviews:export_annotated_version", args=[sub.pk, ver.id]) + "?format=docx"
                )
                self.assertEqual(exp_docx.status_code, 200)
                self.assertIn("wordprocessingml.document", exp_docx["Content-Type"])

    def test_import_google_doc_comments_with_author_badge_and_replies(self):
        import zipfile
        from unittest.mock import patch
        from pypdf import PdfWriter

        # Build a genuine Google-Docs-style exported .docx with comment, reply, author names, and quoted range
        doc_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p>"
            "<w:r><w:t>Intro text </w:t></w:r>"
            '<w:commentRangeStart w:id="0"/>'
            "<w:r><w:t>Panini Sutra 1.1.1</w:t></w:r>"
            '<w:commentRangeEnd w:id="0"/>'
            '<w:r><w:commentReference w:id="0"/></w:r>'
            "</w:p></w:body></w:document>"
        )
        comments_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml">'
            '<w:comment w:id="0" w:author="Dr. Kavita Sharma" w:date="2026-01-10T09:00:00Z">'
            '<w:p w14:paraId="AAAA0001"><w:r><w:t>Please cite Kasika commentary here.</w:t></w:r></w:p>'
            "</w:comment>"
            '<w:comment w:id="1" w:author="Prof. Nair" w:date="2026-01-11T10:00:00Z">'
            '<w:p w14:paraId="AAAA0002"><w:r><w:t>Agreed, add Nyasa reference too.</w:t></w:r></w:p>'
            "</w:comment>"
            "</w:comments>"
        )
        ext_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w15:commentsEx xmlns:w15="http://schemas.microsoft.com/office/word/2012/wordml">'
            '<w15:commentEx w15:paraId="AAAA0001" w15:done="0"/>'
            '<w15:commentEx w15:paraId="AAAA0002" w15:paraIdParent="AAAA0001" w15:done="0"/>'
            "</w15:commentsEx>"
        )
        docx_buf = io.BytesIO()
        with zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("word/document.xml", doc_xml)
            zf.writestr("word/comments.xml", comments_xml)
            zf.writestr("word/commentsExtended.xml", ext_xml)
        fake_gdoc_docx = docx_buf.getvalue()

        w = PdfWriter()
        w.add_blank_page(width=612, height=792)
        pdf_buf = io.BytesIO()
        w.write(pdf_buf)

        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "GDoc Previous Review Study",
                    "pdf_file": SimpleUploadedFile("gdoc_paper.pdf", pdf_buf.getvalue(), content_type="application/pdf"),
                    "google_docs_url": "https://docs.google.com/document/d/1TestDocId123456789/edit",
                },
            )
            sub = Submission.objects.get()
            ver = sub.latest_version

            # Detail page shows Import Google Doc Comments button
            self.client.force_login(self.coordinator)
            detail = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertContains(detail, "Import Google Doc Comments")

            # Run import -> extracts parent comment + reply with exact original names
            import_url = reverse("reviews:import_gdoc_comments", args=[sub.pk, ver.id])
            with patch("reviews.gdocs_importer.fetch_google_doc_docx", return_value=("1TestDocId123456789", fake_gdoc_docx)):
                resp = self.client.post(import_url)
                self.assertEqual(resp.status_code, 302)
                # Second import is idempotent (no duplicates)
                self.client.post(import_url)

            api_resp = self.client.get(reverse("reviews:version_annotations_api", args=[sub.pk, ver.id]))
            self.assertEqual(api_resp.status_code, 200)
            anns = api_resp.json()["annotations"]
            self.assertEqual(len(anns), 1)
            self.assertEqual(anns[0]["author_label"], "Dr. Kavita Sharma")
            self.assertTrue(anns[0]["is_imported_from_previous_review"])
            self.assertEqual(anns[0]["selected_text"], "Panini Sutra 1.1.1")
            self.assertIn("Kasika", anns[0]["body"])
            self.assertEqual(len(anns[0]["replies"]), 1)
            self.assertEqual(anns[0]["replies"][0]["author_label"], "Prof. Nair")
            self.assertIn("Nyasa", anns[0]["replies"][0]["body"])

            # Imported comments do NOT falsely trigger Ongoing Review badge on Admin dashboard
            dash = self.client.get(reverse("reviews:dashboard"))
            self.assertNotContains(dash, "Ongoing Review")

            # Exported annotated PDF preserves the badge and commenter name
            from pypdf import PdfReader

            exp = self.client.get(reverse("reviews:export_annotated_version", args=[sub.pk, ver.id]) + "?format=pdf")
            self.assertEqual(exp.status_code, 200)
            exp_reader = PdfReader(io.BytesIO(exp.content))
            annots = [a.get_object() for a in exp_reader.pages[0].get("/Annots", [])]
            self.assertEqual(len(annots), 1)
            self.assertEqual(str(annots[0].get("/T")), "Dr. Kavita Sharma")
            self.assertIn("Extracted from previous review", str(annots[0].get("/Contents")))
            self.assertIn("Prof. Nair", str(annots[0].get("/Contents")))

    def test_pdf_validator_allows_files_larger_than_25mb(self):
        from reviews.models import validate_pdf_file

        class FakeLargePDF(io.BytesIO):
            name = "large_grantha.pdf"
            size = 40 * 1024 * 1024  # 40 MB

        # Must not raise ValidationError for size > 25 MB
        validate_pdf_file(FakeLargePDF(b"%PDF-1.7\n%large-manuscript\n%%EOF"))

    def test_coauthor_add_before_and_after_submission_dashboard_access_and_notifications(self):
        coauthor1 = User.objects.create_user(
            email="co1@sanskrit.ac.in",
            enrollment_id="CSU2025091",
            full_name="Ananya Coauthor",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )
        coauthor2 = User.objects.create_user(
            email="co2@sanskrit.ac.in",
            enrollment_id="CSU2025092",
            full_name="Rohan Coauthor",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )
        outsider = User.objects.create_user(
            email="outsider@sanskrit.ac.in",
            enrollment_id="CSU2025099",
            full_name="Other Scholar",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )

        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)

            # 0. Student name search API returns matching registered students only (no teachers/self/emails)
            search_resp = self.client.get(reverse("reviews:search_students_api") + "?q=Ananya")
            self.assertEqual(search_resp.status_code, 200)
            results = search_resp.json()["students"]
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["id"], coauthor1.id)
            self.assertEqual(results[0]["full_name"], "Ananya Coauthor")
            self.assertNotIn("email", results[0])

            # 1. Unregistered email rejected before submitting
            bad_resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Joint Nyaya Paper",
                    "co_author_identifiers": "nobody@example.com",
                    "pdf_file": self._pdf("joint.pdf"),
                },
            )
            self.assertEqual(bad_resp.status_code, 200)
            self.assertContains(bad_resp, "must register an account first")
            self.assertEqual(Submission.objects.count(), 0)

            # 2. Submit WITH registered coauthor1 selected via search bar (co_author_ids)
            mail.outbox.clear()
            ok_resp = self.client.post(
                reverse("reviews:submission_create"),
                {
                    "title": "Joint Nyaya Paper",
                    "co_author_ids": str(coauthor1.id),
                    "pdf_file": self._pdf("joint.pdf"),
                },
            )
            sub = Submission.objects.get()
            self.assertRedirects(ok_resp, reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertTrue(sub.co_authors.filter(id=coauthor1.id).exists())
            self.assertTrue(any(coauthor1.email in m.to and "Co-Author" in m.subject for m in mail.outbox))

            # coauthor1 sees the paper on their Student Dashboard + popup alert + can open & upload revision
            self.client.force_login(coauthor1)
            co1_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(co1_dash, "Joint Nyaya Paper")
            self.assertContains(co1_dash, "Co-Author")
            self.assertContains(co1_dash, "Added as Co-Author")
            self.assertEqual(self.client.get(reverse("reviews:submission_detail", args=[sub.pk])).status_code, 200)

            # coauthor1 can upload revision v2
            rev_resp = self.client.post(
                reverse("reviews:upload_revision", args=[sub.pk]),
                {"pdf_file": self._pdf("joint_v2.pdf"), "response_to_reviewers": "Co-author updated citations."},
            )
            self.assertRedirects(rev_resp, reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertEqual(sub.versions.count(), 2)

            # Outsider cannot access the paper
            self.client.force_login(outsider)
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Joint Nyaya Paper")
            self.assertEqual(self.client.get(reverse("reviews:submission_detail", args=[sub.pk])).status_code, 403)

            # 3. Primary student adds coauthor2 AFTER submission via modal student-name search (student_id)
            self.client.force_login(self.student)
            excl_resp = self.client.get(
                reverse("reviews:search_students_api") + f"?exclude_submission={sub.pk}&q=Coauthor"
            )
            excl_ids = [s["id"] for s in excl_resp.json()["students"]]
            self.assertNotIn(coauthor1.id, excl_ids)
            self.assertIn(coauthor2.id, excl_ids)

            add_resp = self.client.post(
                reverse("reviews:add_coauthor", args=[sub.pk]),
                {"student_id": str(coauthor2.id)},
            )
            self.assertRedirects(add_resp, reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertTrue(sub.co_authors.filter(id=coauthor2.id).exists())

            # coauthor2 sees the paper on their Student Dashboard
            self.client.force_login(coauthor2)
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Joint Nyaya Paper")

            # 4. Coordinator approves -> primary author AND co-authors get neutral Submission Approved email + popup
            mail.outbox.clear()
            self.client.force_login(self.coordinator)
            self.client.post(
                reverse("reviews:submit_review", args=[sub.pk]),
                {"recommendation": ReviewFeedback.Recommendation.APPROVE},
            )
            self.assertTrue(any(coauthor1.email in m.to and "Submission Approved" in m.subject for m in mail.outbox))
            self.assertTrue(any(coauthor2.email in m.to and "Submission Approved" in m.subject for m in mail.outbox))
            self.client.force_login(coauthor1)
            self.assertContains(self.client.get(reverse("reviews:dashboard")), "Congratulations! Submission Approved")

            # 5. Primary student removes coauthor2 -> coauthor2 loses access
            self.client.force_login(self.student)
            self.client.post(reverse("reviews:remove_coauthor", args=[sub.pk, coauthor2.id]))
            self.client.force_login(coauthor2)
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Joint Nyaya Paper")
            self.assertEqual(self.client.get(reverse("reviews:submission_detail", args=[sub.pk])).status_code, 403)

    def test_student_can_delete_submission_and_removes_from_all_dashboards_and_storage(self):
        import os

        other_student = User.objects.create_user(
            email="other_del@sanskrit.ac.in",
            full_name="Other Del Student",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )
        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {"title": "Removable Draft Paper", "pdf_file": self._pdf("removable.pdf")},
            )
            sub = Submission.objects.get()
            sub.assigned_teachers.set([self.teacher])
            ver = sub.latest_version
            file_path = ver.pdf_file.path
            self.assertTrue(os.path.isfile(file_path))

            # Admin dashboard initially shows the paper and its unread alert
            self.client.force_login(self.coordinator)
            coord_before = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(coord_before, "Removable Draft Paper")
            # Admin detail page does NOT show the student-only Delete Submission button
            self.assertNotContains(self.client.get(reverse("reviews:submission_detail", args=[sub.pk])), "Delete Submission")

            # Other users cannot delete it
            for forbidden_user in (other_student, self.teacher, self.coordinator):
                self.client.force_login(forbidden_user)
                self.assertEqual(
                    self.client.post(reverse("reviews:delete_submission", args=[sub.pk])).status_code,
                    403,
                )

            # Submitting student sees the button and deletes the submission
            self.client.force_login(self.student)
            detail_stu = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertContains(detail_stu, "Delete Submission")
            del_resp = self.client.post(reverse("reviews:delete_submission", args=[sub.pk]))
            self.assertRedirects(del_resp, reverse("reviews:dashboard"))

            # Completely removed from DB, storage, Student dashboard, Teacher dashboard, and Admin dashboard
            self.assertEqual(Submission.objects.count(), 0)
            self.assertEqual(PortalNotification.objects.count(), 0)
            self.assertFalse(os.path.isfile(file_path))

            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Removable Draft Paper")
            self.client.force_login(self.coordinator)
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Removable Draft Paper")
            self.client.force_login(self.teacher)
            self.assertNotContains(self.client.get(reverse("reviews:dashboard")), "Removable Draft Paper")

    def test_commenter_can_delete_own_general_comment_only(self):
        from reviews.models import SubmissionComment

        with override_settings(MEDIA_ROOT=self.media_dir):
            self.client.force_login(self.student)
            self.client.post(
                reverse("reviews:submission_create"),
                {"title": "General Comment Delete Test", "pdf_file": self._pdf("gc.pdf")},
            )
            sub = Submission.objects.get()
            sub.assigned_teachers.set([self.teacher])

            # Student posts a general comment
            self.client.post(
                reverse("reviews:add_comment", args=[sub.pk]),
                {"page_ref": "p. 1", "body": "Student general note to delete."},
            )
            stu_comment = SubmissionComment.objects.get()

            # Teacher posts a general comment
            self.client.force_login(self.teacher)
            self.client.post(
                reverse("reviews:add_comment", args=[sub.pk]),
                {"page_ref": "p. 2", "body": "Reviewer general note."},
            )
            teacher_comment = SubmissionComment.objects.exclude(pk=stu_comment.pk).get()

            # Teacher cannot delete Student's comment (403)
            self.assertEqual(
                self.client.post(reverse("reviews:delete_comment", args=[sub.pk, stu_comment.pk])).status_code,
                403,
            )
            # Teacher CAN delete their own comment
            t_del = self.client.post(reverse("reviews:delete_comment", args=[sub.pk, teacher_comment.pk]))
            self.assertEqual(t_del.status_code, 302)
            self.assertFalse(SubmissionComment.objects.filter(pk=teacher_comment.pk).exists())

            # Student sees Delete button on their own comment and deletes it
            self.client.force_login(self.student)
            detail = self.client.get(reverse("reviews:submission_detail", args=[sub.pk]))
            self.assertContains(detail, reverse("reviews:delete_comment", args=[sub.pk, stu_comment.pk]))
            s_del = self.client.post(reverse("reviews:delete_comment", args=[sub.pk, stu_comment.pk]))
            self.assertEqual(s_del.status_code, 302)
            self.assertEqual(SubmissionComment.objects.count(), 0)

    def test_ta_student_submission_tracker_roster_filters_and_permissions(self):
        ta = User.objects.create_user(
            email="ta_tracker@sanskrit.ac.in",
            full_name="TA Tracker",
            password="Password#123",
            role=User.Role.TA,
            must_set_password=False,
        )
        # Roster student who registered with their exact roster email (no paper yet)
        amritha = User.objects.create_user(
            email="amritha.csu@sanskrit.ac.in",
            full_name="Amritha R",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )
        # Roster student who registered with a personal email matching their name
        hardik = User.objects.create_user(
            email="hardik.personal@gmail.com",
            full_name="Hardik Joshi",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )
        # Co-author student on Hardik's paper
        coauthor = User.objects.create_user(
            email="bibekpaudel@sanskrit.ac.in",
            full_name="Bibek Paudel",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )
        sub = Submission.objects.create(
            student=hardik,
            title="Vyakarana Monograph",
            submission_type=Submission.SubmissionType.GRANTHA,
            status=Submission.Status.UNDER_REVIEW,
        )
        sub.co_authors.add(coauthor)

        url = reverse("reviews:student_tracker")

        # Student and Teacher are blocked (403)
        for denied_user in (self.student, self.teacher):
            self.client.force_login(denied_user)
            self.assertEqual(self.client.get(url).status_code, 403)

        # Coordinator and TA can access
        self.client.force_login(self.coordinator)
        self.assertEqual(self.client.get(url).status_code, 200)

        self.client.force_login(ta)
        dash = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(dash, url)
        self.assertContains(dash, "Student Status Tracker")

        tracker = self.client.get(url)
        self.assertEqual(tracker.status_code, 200)
        # Unregistered roster student appears as No Account Yet
        self.assertContains(tracker, "Adarsh Dubey")
        self.assertContains(tracker, "adarshsamved@sanskrit.ac.in")
        self.assertContains(tracker, "No Account Yet")
        # Registered student with no paper appears once (not duplicated as No Account Yet)
        self.assertEqual(sum(1 for r in tracker.context["rows"] if r["email"] == amritha.email), 1)
        # Personal-email match avoids duplicate Hardik Joshi row and links submitted paper
        self.assertEqual(sum(1 for r in tracker.context["rows"] if r["full_name"] == "Hardik Joshi"), 1)
        self.assertContains(tracker, "hardik.personal@gmail.com")
        self.assertContains(tracker, "hardikjoshi@sanskrit.ac.in")
        self.assertContains(tracker, "Vyakarana Monograph")
        self.assertContains(tracker, reverse("reviews:submission_detail", args=[sub.pk]))
        self.assertContains(tracker, "Co-Author")

        # Filters work cleanly
        no_acc = self.client.get(url + "?status=no_account")
        self.assertContains(no_acc, "Adarsh Dubey")
        self.assertNotContains(no_acc, "amritha.csu@sanskrit.ac.in")
        self.assertNotContains(no_acc, "hardik.personal@gmail.com")

        not_sub = self.client.get(url + "?status=not_submitted")
        self.assertContains(not_sub, "Amritha R")
        self.assertNotContains(not_sub, "Adarsh Dubey")
        self.assertNotContains(not_sub, "Hardik Joshi")

        sub_any = self.client.get(url + "?status=submitted_any&type=grantha&q=Vyakarana")
        self.assertContains(sub_any, "Hardik Joshi")
        self.assertContains(sub_any, "Bibek Paudel")
        self.assertNotContains(sub_any, "Amritha R")

        # CSV export works
        csv_resp = self.client.get(url + "?status=submitted_any&export=csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("text/csv", csv_resp["Content-Type"])
        csv_body = csv_resp.content.decode("utf-8-sig")
        self.assertIn("Vyakarana Monograph", csv_body)
        self.assertIn("Hardik Joshi", csv_body)

    def test_admin_bulk_and_single_student_cleanup_pending_otp_and_gmail(self):
        import os

        from .models import SubmissionVersion

        with override_settings(MEDIA_ROOT=self.media_dir):
            ta = User.objects.create_user(
                email="ta_cleanup@gmail.com",
                full_name="TA Gmail Keep",
                password="Password#123",
                role=User.Role.TA,
                must_set_password=False,
            )
            gmail_teacher = User.objects.create_user(
                email="tea_cleanup@gmail.com",
                full_name="Teacher Gmail Keep",
                password="Password#123",
                role=User.Role.TEACHER,
                must_set_password=False,
            )
            pending_teacher = User.objects.create_user(
                email="pending_tea@sanskrit.ac.in",
                full_name="Teacher Inactive Keep",
                password="Password#123",
                role=User.Role.TEACHER,
                is_active=False,
                must_set_password=False,
            )
            pending_student = User.objects.create_user(
                email="pending@sanskrit.ac.in",
                full_name="Pending OTP Scholar",
                password="Password#123",
                role=User.Role.STUDENT,
                is_active=False,
                must_set_password=False,
            )
            gmail_student = User.objects.create_user(
                email="gmail_stu@gmail.com",
                full_name="Gmail Scholar",
                password="Password#123",
                role=User.Role.STUDENT,
                is_active=True,
                must_set_password=False,
            )
            keep_student = User.objects.create_user(
                email="keep@sanskrit.ac.in",
                full_name="Keep Scholar",
                password="Password#123",
                role=User.Role.STUDENT,
                is_active=True,
                must_set_password=False,
            )

            owned_sub = Submission.objects.create(student=gmail_student, title="Gmail Owned Paper")
            owned_ver = SubmissionVersion.objects.create(
                submission=owned_sub,
                version_number=1,
                pdf_file=self._pdf("gmail_owned.pdf"),
                uploaded_by=gmail_student,
            )
            owned_path = owned_ver.pdf_file.path
            self.assertTrue(os.path.exists(owned_path))

            shared_sub = Submission.objects.create(student=keep_student, title="Shared Paper Keep")
            shared_sub.co_authors.add(gmail_student)

            tracker_url = reverse("reviews:student_tracker")
            bulk_url = reverse("reviews:bulk_delete_students_admin")
            single_url = reverse("reviews:delete_student_account_admin", args=[gmail_student.pk])

            # TA, Teacher, and Student cannot access cleanup endpoints; TA sees no delete UI
            for denied_user in (ta, self.teacher, self.student):
                self.client.force_login(denied_user)
                self.assertEqual(self.client.post(bulk_url, {"action": "pending_otp"}).status_code, 403)
                self.assertEqual(self.client.post(single_url).status_code, 403)

            self.client.force_login(ta)
            ta_page = self.client.get(tracker_url)
            self.assertNotContains(ta_page, "Delete Pending OTP")
            self.assertNotContains(ta_page, "Delete @gmail.com Students")
            self.assertNotContains(ta_page, "Admin Account Cleanup")

            # Coordinator sees cleanup controls with accurate counts
            self.client.force_login(self.coordinator)
            coord_page = self.client.get(tracker_url)
            self.assertContains(coord_page, "Admin Account Cleanup")
            self.assertContains(coord_page, "Delete Pending OTP (1)")
            self.assertContains(coord_page, "Delete @gmail.com Students (1)")
            self.assertContains(coord_page, "Delete Both (2)")

            # Bulk delete Pending OTP deletes ONLY inactive student (not inactive teacher)
            self.client.post(bulk_url, {"action": "pending_otp"})
            self.assertFalse(User.objects.filter(pk=pending_student.pk).exists())
            self.assertTrue(User.objects.filter(pk=pending_teacher.pk).exists())
            self.assertTrue(User.objects.filter(pk=gmail_student.pk).exists())

            # Bulk delete @gmail.com deletes ONLY gmail student + owned file, preserves co-authored paper & gmail staff
            self.client.post(bulk_url, {"action": "gmail"})
            self.assertFalse(User.objects.filter(pk=gmail_student.pk).exists())
            self.assertFalse(Submission.objects.filter(pk=owned_sub.pk).exists())
            self.assertFalse(os.path.exists(owned_path))
            shared_sub.refresh_from_db()
            self.assertEqual(shared_sub.co_authors.count(), 0)
            self.assertTrue(User.objects.filter(pk=keep_student.pk).exists())
            self.assertTrue(User.objects.filter(pk=ta.pk).exists())
            self.assertTrue(User.objects.filter(pk=gmail_teacher.pk).exists())

            # Combined bulk delete removes both on fresh pair
            p2 = User.objects.create_user(
                email="p2@sanskrit.ac.in", full_name="P2", password="Password#123", role=User.Role.STUDENT, is_active=False
            )
            g2 = User.objects.create_user(
                email="g2@gmail.com", full_name="G2", password="Password#123", role=User.Role.STUDENT, is_active=True
            )
            self.client.post(bulk_url, {"action": "pending_otp_and_gmail"})
            self.assertFalse(User.objects.filter(pk__in=[p2.pk, g2.pk]).exists())

            # Single delete works for student and returns 404 for non-student (TA/Teacher/Coordinator)
            self.assertEqual(
                self.client.post(reverse("reviews:delete_student_account_admin", args=[ta.pk])).status_code,
                404,
            )
            self.client.post(reverse("reviews:delete_student_account_admin", args=[keep_student.pk]))
            self.assertFalse(User.objects.filter(pk=keep_student.pk).exists())

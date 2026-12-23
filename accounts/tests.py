import io
import re

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from .models import EmailOTP, User
from .utils import get_teacher_invite_token, import_students_from_csv


class AccountsFlowTests(TestCase):
    def test_csv_import_creates_and_updates_students(self):
        csv_content = (
            "Enrollment ID,Full Name,CSU Email Address,Batch\n"
            "CSU2025001,Aarav Sharma,aarav@sanskrit.ac.in,2025\n"
            "CSU2025002,Meera Iyer,meera@sanskrit.ac.in,2025\n"
            "CSU2025003,Missing Email,,2025\n"
        )
        summary = import_students_from_csv(io.BytesIO(csv_content.encode("utf-8")))
        self.assertEqual(summary["created"], 2)
        self.assertEqual(summary["skipped"], 1)
        aarav = User.objects.get(enrollment_id="CSU2025001")
        self.assertTrue(aarav.must_set_password)
        self.assertEqual(aarav.role, User.Role.STUDENT)

    def test_first_time_otp_login_and_password_setup_via_enrollment_id(self):
        student = User.objects.create_user(
            email="scholar1@sanskrit.ac.in",
            full_name="Scholar One",
            enrollment_id="CSU2025010",
            role=User.Role.STUDENT,
        )
        # Request OTP via Enrollment ID
        resp = self.client.post(reverse("accounts:otp_request"), {"identifier": "CSU2025010"})
        self.assertRedirects(resp, reverse("accounts:otp_verify"))
        self.assertEqual(len(mail.outbox), 1)
        match = re.search(r"\b(\d{6})\b", mail.outbox[0].body)
        self.assertIsNotNone(match)
        otp_code = match.group(1)

        # Verify OTP -> redirected to set_password
        resp = self.client.post(reverse("accounts:otp_verify"), {"otp_code": otp_code})
        self.assertRedirects(resp, reverse("accounts:set_password"))

        # Middleware blocks dashboard until password is set
        resp = self.client.get(reverse("reviews:dashboard"))
        self.assertRedirects(resp, reverse("accounts:set_password"))

        # Set initial password
        resp = self.client.post(
            reverse("accounts:set_password"),
            {"new_password1": "Setubandha#2026", "new_password2": "Setubandha#2026"},
        )
        self.assertRedirects(resp, reverse("reviews:dashboard"))
        student.refresh_from_db()
        self.assertFalse(student.must_set_password)

        # Logout and log back in with Enrollment ID + Password
        self.client.post(reverse("accounts:logout"))
        resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": "csu2025010", "password": "Setubandha#2026"},
        )
        self.assertRedirects(resp, reverse("reviews:dashboard"))

        # Change password
        resp = self.client.post(
            reverse("accounts:change_password"),
            {
                "old_password": "Setubandha#2026",
                "new_password1": "Setubandha#2027",
                "new_password2": "Setubandha#2027",
            },
        )
        self.assertRedirects(resp, reverse("reviews:dashboard"))

    def test_otp_lockout_after_max_attempts(self):
        user = User.objects.create_user(
            email="lock@sanskrit.ac.in",
            full_name="Lock Test",
            enrollment_id="CSU2025099",
        )
        otp, real_code = EmailOTP.generate_for_user(user)
        wrong_code = "000000" if real_code != "000000" else "111111"
        for _ in range(EmailOTP.MAX_ATTEMPTS):
            ok, _ = otp.verify(wrong_code)
            self.assertFalse(ok)
        ok, err = otp.verify(real_code)
        self.assertFalse(ok)
        self.assertTrue(otp.is_used)
        self.assertIn("used", err.lower())

    def test_unified_login_for_student_teacher_and_coordinator(self):
        student = User.objects.create_user(
            email="student_portal@sanskrit.ac.in",
            full_name="Scholar Portal",
            enrollment_id="CSU2025050",
            role=User.Role.STUDENT,
            password="Password#123",
            must_set_password=False,
        )
        teacher = User.objects.create_user(
            email="teacher_portal@sanskrit.ac.in",
            full_name="Prof. Portal",
            role=User.Role.TEACHER,
            password="Password#123",
            must_set_password=False,
        )
        coordinator = User.objects.create_user(
            email="coord_portal@sanskrit.ac.in",
            full_name="Coord Portal",
            role=User.Role.COORDINATOR,
            password="Password#123",
            must_set_password=False,
        )

        # Single common login page for all three roles (no Student/Staff portal split)
        page = self.client.get(reverse("accounts:login"))
        self.assertContains(page, "Portal Sign In")
        self.assertNotContains(page, "Switch to Staff Login")
        self.assertNotContains(page, "full_name")

        # Student logs in on the common login page
        resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": student.enrollment_id, "password": "Password#123"},
        )
        self.assertRedirects(resp, reverse("reviews:dashboard"))
        self.client.post(reverse("accounts:logout"))

        # Teacher logs in on the exact same common login page
        resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": teacher.email, "password": "Password#123"},
        )
        self.assertRedirects(resp, reverse("reviews:dashboard"))
        self.client.post(reverse("accounts:logout"))

        # Coordinator logs in on the exact same common login page
        resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": coordinator.email, "password": "Password#123"},
        )
        self.assertRedirects(resp, reverse("reviews:dashboard"))

    def test_student_registration_and_email_otp_verification(self):
        mail.outbox.clear()
        resp = self.client.get(reverse("accounts:register"))
        self.assertEqual(resp.status_code, 200)

        # Register new student
        resp = self.client.post(
            reverse("accounts:register"),
            {
                "full_name": "Ananya Sharma",
                "email": "ananya@example.com",
                "enrollment_id": "CSU2026101",
                "batch": "2026-2028",
                "password1": "Setubandha#2026",
                "password2": "Setubandha#2026",
            },
        )
        self.assertRedirects(resp, reverse("accounts:register_verify"))

        # Account exists as inactive student until OTP is verified
        user = User.objects.get(email="ananya@example.com")
        self.assertFalse(user.is_active)
        self.assertEqual(user.role, User.Role.STUDENT)
        self.assertEqual(len(mail.outbox), 1)
        match = re.search(r"\b(\d{6})\b", mail.outbox[0].body)
        self.assertIsNotNone(match)
        otp_code = match.group(1)

        # Cannot log in before verifying OTP (redirected with warning to complete registration)
        login_resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": "ananya@example.com", "password": "Setubandha#2026"},
        )
        self.assertRedirects(login_resp, reverse("accounts:register"))
        self.assertFalse(login_resp.wsgi_request.user.is_authenticated)

        # Wrong OTP fails and keeps account inactive
        wrong_code = "000000" if otp_code != "000000" else "111111"
        bad_verify = self.client.post(reverse("accounts:register_verify"), {"otp_code": wrong_code})
        self.assertEqual(bad_verify.status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

        # Correct OTP activates account, logs in, and redirects to dashboard
        ok_verify = self.client.post(reverse("accounts:register_verify"), {"otp_code": otp_code})
        self.assertRedirects(ok_verify, reverse("reviews:dashboard"))
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertFalse(user.must_set_password)

        # Logout and verify duplicate registration with same active email is rejected
        self.client.post(reverse("accounts:logout"))
        dup_resp = self.client.post(
            reverse("accounts:register"),
            {
                "full_name": "Duplicate User",
                "email": "ananya@example.com",
                "password1": "Setubandha#2026",
                "password2": "Setubandha#2026",
            },
        )
        self.assertEqual(dup_resp.status_code, 200)
        self.assertContains(dup_resp, "already exists")

    def test_teacher_invite_only_registration_and_admin_copy_button(self):
        mail.outbox.clear()
        token = get_teacher_invite_token()
        invite_url = reverse("accounts:register_teacher", args=[token])

        # Invite URL is never linked in common login/register pages
        self.assertNotContains(self.client.get(reverse("accounts:login")), "reviewer-invite")
        self.assertNotContains(self.client.get(reverse("accounts:register")), "reviewer-invite")

        # Invalid token returns 404
        bad_url = reverse("accounts:register_teacher", args=["wrong-token-value"])
        self.assertEqual(self.client.get(bad_url).status_code, 404)

        # Coordinator sees Copy Reviewer Invite Link button with URL; Student does NOT
        coord = User.objects.create_user(
            email="coord_inv@sanskrit.ac.in",
            full_name="Coord",
            password="Password#123",
            role=User.Role.COORDINATOR,
            must_set_password=False,
        )
        stu = User.objects.create_user(
            email="stu_inv@sanskrit.ac.in",
            full_name="Stu",
            password="Password#123",
            role=User.Role.STUDENT,
            must_set_password=False,
        )
        self.client.force_login(coord)
        coord_dash = self.client.get(reverse("reviews:dashboard"))
        self.assertContains(coord_dash, "Copy Reviewer Invite Link")
        self.assertContains(coord_dash, invite_url)

        # Coordinator opening the copied invite link sees the registration form (not bounced back to dashboard)
        coord_open = self.client.get(invite_url)
        self.assertEqual(coord_open.status_code, 200)
        self.assertContains(coord_open, "Teacher / Reviewer Registration")

        self.client.force_login(stu)
        stu_dash = self.client.get(reverse("reviews:dashboard"))
        self.assertNotContains(stu_dash, "Copy Reviewer Invite Link")
        self.assertNotContains(stu_dash, token)
        self.client.post(reverse("accounts:logout"))

        # Valid invite URL registers teacher, sends OTP, and activates on OTP verify
        resp = self.client.post(
            invite_url,
            {
                "full_name": "Prof. Madhava",
                "email": "madhava@example.com",
                "department_or_domain": "Vedanta",
                "password1": "Setubandha#2026",
                "password2": "Setubandha#2026",
            },
        )
        self.assertRedirects(resp, reverse("accounts:register_teacher_verify"))
        teacher = User.objects.get(email="madhava@example.com")
        self.assertFalse(teacher.is_active)
        self.assertEqual(teacher.role, User.Role.TEACHER)
        self.assertEqual(len(mail.outbox), 1)
        otp_code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)

        ok = self.client.post(reverse("accounts:register_teacher_verify"), {"otp_code": otp_code})
        self.assertRedirects(ok, reverse("reviews:dashboard"))
        teacher.refresh_from_db()
        self.assertTrue(teacher.is_active)

    def test_account_details_update_and_email_change_otp_for_all_roles(self):
        student = User.objects.create_user(
            email="stu_prof@sanskrit.ac.in",
            full_name="Old Student Name",
            enrollment_id="CSU2026200",
            role=User.Role.STUDENT,
            password="Password#123",
            must_set_password=False,
        )
        teacher = User.objects.create_user(
            email="tea_prof@sanskrit.ac.in",
            full_name="Old Teacher Name",
            role=User.Role.TEACHER,
            password="Password#123",
            must_set_password=False,
        )
        admin = User.objects.create_user(
            email="adm_prof@sanskrit.ac.in",
            full_name="Old Admin Name",
            role=User.Role.COORDINATOR,
            password="Password#123",
            must_set_password=False,
        )

        # All three roles see Account Details on their dashboard
        for u in (student, teacher, admin):
            self.client.force_login(u)
            dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(dash, reverse("accounts:profile"))
            prof = self.client.get(reverse("accounts:profile"))
            self.assertEqual(prof.status_code, 200)

        # Student updates name + requests email change -> name updates immediately, email waits for OTP
        mail.outbox.clear()
        self.client.force_login(student)
        resp = self.client.post(
            reverse("accounts:profile"),
            {
                "full_name": "Updated Student Name",
                "email": "new_stu@example.com",
                "enrollment_id": "CSU2026200",
                "batch": "2026-2028",
                "department_or_domain": "Nyaya",
            },
        )
        self.assertRedirects(resp, reverse("accounts:verify_email_change"))
        student.refresh_from_db()
        self.assertEqual(student.full_name, "Updated Student Name")
        self.assertEqual(student.department_or_domain, "Nyaya")
        self.assertEqual(student.email, "stu_prof@sanskrit.ac.in")  # not changed until OTP verified

        # OTP was sent to the NEW email address
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["new_stu@example.com"])
        otp_code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)

        # Wrong OTP leaves email unchanged
        wrong = "000000" if otp_code != "000000" else "111111"
        bad = self.client.post(reverse("accounts:verify_email_change"), {"otp_code": wrong})
        self.assertEqual(bad.status_code, 200)
        student.refresh_from_db()
        self.assertEqual(student.email, "stu_prof@sanskrit.ac.in")

        # Valid OTP updates email
        ok = self.client.post(reverse("accounts:verify_email_change"), {"otp_code": otp_code})
        self.assertRedirects(ok, reverse("accounts:profile"))
        student.refresh_from_db()
        self.assertEqual(student.email, "new_stu@example.com")

        # Teacher cannot take an email already used by another user
        self.client.force_login(teacher)
        dup = self.client.post(
            reverse("accounts:profile"),
            {
                "full_name": "Prof. Updated",
                "email": "adm_prof@sanskrit.ac.in",
                "department_or_domain": "Vedanta",
            },
        )
        self.assertEqual(dup.status_code, 200)
        self.assertContains(dup, "already associated")

        # Admin updates name & domain directly without OTP when email is unchanged
        mail.outbox.clear()
        self.client.force_login(admin)
        resp_adm = self.client.post(
            reverse("accounts:profile"),
            {
                "full_name": "Admin Updated",
                "email": "adm_prof@sanskrit.ac.in",
                "department_or_domain": "IKS Editorial",
            },
        )
        self.assertRedirects(resp_adm, reverse("accounts:profile"))
        self.assertEqual(len(mail.outbox), 0)
        admin.refresh_from_db()
        self.assertEqual(admin.full_name, "Admin Updated")

    def test_csrf_enforced_student_registration_behind_https_proxy(self):
        from django.test import Client

        mail.outbox.clear()
        client = Client(enforce_csrf_checks=True)
        get_resp = client.get(
            reverse("accounts:register"),
            HTTP_HOST="127.0.0.1:8000",
            HTTP_X_FORWARDED_PROTO="https",
        )
        self.assertEqual(get_resp.status_code, 200)
        csrf = get_resp.cookies["csrftoken"].value

        post_resp = client.post(
            reverse("accounts:register"),
            {
                "csrfmiddlewaretoken": csrf,
                "full_name": "Proxy Scholar",
                "email": "proxy_scholar@example.com",
                "password1": "Setubandha#2026",
                "password2": "Setubandha#2026",
            },
            HTTP_HOST="127.0.0.1:8000",
            HTTP_X_FORWARDED_PROTO="https",
            HTTP_ORIGIN="https://127.0.0.1:8000",
        )
        self.assertRedirects(post_resp, reverse("accounts:register_verify"), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        otp_code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)

        verify_get = client.get(
            reverse("accounts:register_verify"),
            HTTP_HOST="127.0.0.1:8000",
            HTTP_X_FORWARDED_PROTO="https",
        )
        csrf2 = verify_get.cookies["csrftoken"].value
        verify_post = client.post(
            reverse("accounts:register_verify"),
            {"csrfmiddlewaretoken": csrf2, "otp_code": otp_code},
            HTTP_HOST="127.0.0.1:8000",
            HTTP_X_FORWARDED_PROTO="https",
            HTTP_ORIGIN="https://127.0.0.1:8000",
        )
        self.assertRedirects(verify_post, reverse("reviews:dashboard"), fetch_redirect_response=False)
        self.assertTrue(User.objects.get(email="proxy_scholar@example.com").is_active)

    def test_no_store_headers_and_friendly_csrf_recovery(self):
        from django.test import Client

        # Dynamic HTML pages carry no-store so Back button never serves stale CSRF tokens or logged-out pages
        resp = self.client.get(reverse("accounts:login"))
        self.assertIn("no-store", resp["Cache-Control"])

        # Expired reviewer OTP verification session redirects cleanly instead of 404
        expired = self.client.get(reverse("accounts:register_teacher_verify"))
        self.assertRedirects(expired, reverse("accounts:login"))

        # Stale/missing CSRF token renders friendly recovery page instead of raw Django 403
        strict = Client(enforce_csrf_checks=True)
        bad_csrf = strict.post(
            reverse("accounts:login"),
            {"identifier": "x@example.com", "password": "wrong"},
            HTTP_HOST="127.0.0.1:8000",
        )
        self.assertEqual(bad_csrf.status_code, 403)
        self.assertContains(bad_csrf, "Page Expired", status_code=403)

    def test_role_link_guard_auto_logout_on_mismatched_session(self):
        student = User.objects.create_user(
            email="stu_guard@sanskrit.ac.in",
            full_name="Guard Student",
            role=User.Role.STUDENT,
            password="Password#123",
            must_set_password=False,
        )
        coord = User.objects.create_user(
            email="coord_guard@sanskrit.ac.in",
            full_name="Guard Coordinator",
            role=User.Role.COORDINATOR,
            password="Password#123",
            must_set_password=False,
        )

        # Logged in as Student, then clicks an Admin email link (?as=coordinator)
        self.client.force_login(student)
        resp = self.client.get(reverse("reviews:dashboard") + "?as=coordinator")
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp["Location"])
        self.assertIn("next=", resp["Location"])
        # Student session was automatically logged out
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

        # Logged in as Coordinator, clicking ?as=coordinator works directly without logout
        self.client.force_login(coord)
        ok = self.client.get(reverse("reviews:dashboard") + "?as=coordinator")
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.wsgi_request.user.is_authenticated)

    def test_neondb_database_url_parsing(self):
        from config.settings import _parse_database_url

        cfg = _parse_database_url(
            "postgresql://neondb_owner:p%40ss%2Fword@ep-cool-123.ap-southeast-1.aws.neon.tech:5432/neondb?sslmode=require&channel_binding=require"
        )
        self.assertEqual(cfg["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(cfg["NAME"], "neondb")
        self.assertEqual(cfg["USER"], "neondb_owner")
        self.assertEqual(cfg["PASSWORD"], "p@ss/word")
        self.assertEqual(cfg["HOST"], "ep-cool-123.ap-southeast-1.aws.neon.tech")
        self.assertEqual(cfg["PORT"], "5432")
        self.assertTrue(cfg["CONN_HEALTH_CHECKS"])
        self.assertEqual(cfg["OPTIONS"]["sslmode"], "require")
        self.assertEqual(cfg["OPTIONS"]["channel_binding"], "require")

        # Remote Postgres without explicit sslmode defaults to sslmode=require
        cfg_default_ssl = _parse_database_url("postgres://u:p@ep-abc.neon.tech/mydb")
        self.assertEqual(cfg_default_ssl["OPTIONS"]["sslmode"], "require")

    def test_webhook_email_backend_sends_json_and_handles_errors(self):
        import json
        from unittest.mock import patch

        from django.core.mail import EmailMessage
        from django.test import override_settings

        from accounts.email_backends import WebhookEmailBackend

        captured = {}

        class FakeResp:
            def __init__(self, body, status=200, url="https://script.googleusercontent.com/macros/echo"):
                self._body = body.encode("utf-8")
                self.status = status
                self._url = url

            def read(self):
                return self._body

            def geturl(self):
                return self._url

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_open(self_opener, req, timeout=20):
            captured["url"] = req.full_url
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return FakeResp('{"ok": true}')

        with override_settings(
            EMAIL_WEBHOOK_URL="https://script.google.com/macros/s/test-deploy/exec",
            EMAIL_WEBHOOK_SECRET="top-secret-token",
            DEFAULT_FROM_EMAIL="Setubandha Journal <setubandharesearch@gmail.com>",
        ):
            backend = WebhookEmailBackend(fail_silently=False)
            msg = EmailMessage(
                subject="Test OTP",
                body="Your OTP is 123456",
                to=["scholar@example.com"],
            )
            with patch("urllib.request.OpenerDirector.open", fake_open):
                sent = backend.send_messages([msg])

            self.assertEqual(sent, 1)
            self.assertEqual(captured["url"], "https://script.google.com/macros/s/test-deploy/exec")
            self.assertEqual(captured["payload"]["secret"], "top-secret-token")
            self.assertEqual(captured["payload"]["to"], ["scholar@example.com"])
            self.assertEqual(captured["payload"]["subject"], "Test OTP")
            self.assertEqual(captured["payload"]["from_name"], "Setubandha Journal")

            # Rejected webhook raises when fail_silently=False
            with patch("urllib.request.OpenerDirector.open", return_value=FakeResp('{"ok": false, "error": "Unauthorized"}')):
                with self.assertRaises(RuntimeError):
                    backend.send_messages([msg])

            # Non-JSON HTML response surfaces the actual title/message cleanly
            html_err = FakeResp("<html><head><title>Error</title></head><body>Script function not found: doPost</body></html>")
            with patch("urllib.request.OpenerDirector.open", return_value=html_err):
                with self.assertRaises(RuntimeError) as ctx:
                    backend.send_messages([msg])
                self.assertIn("Script function not found: doPost", str(ctx.exception))

            # And suppresses when fail_silently=True
            silent_backend = WebhookEmailBackend(fail_silently=True)
            with patch("urllib.request.OpenerDirector.open", return_value=FakeResp('{"ok": false, "error": "Unauthorized"}')):
                self.assertEqual(silent_backend.send_messages([msg]), 0)

    def test_brevo_email_backend_sends_json_and_handles_errors(self):
        import io
        import json
        import urllib.error
        from unittest.mock import patch

        from django.core.mail import EmailMessage, EmailMultiAlternatives
        from django.test import override_settings

        from accounts.email_backends import BrevoEmailBackend

        captured = {}

        class FakeResp:
            def __init__(self, body, status=201):
                self._body = body.encode("utf-8")
                self.status = status

            def read(self):
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=20):
            captured["url"] = req.full_url
            captured["method"] = req.get_method()
            captured["headers"] = {k.lower(): v for k, v in req.header_items()}
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return FakeResp('{"messageId": "<msg-123@smtp-relay.brevo.com>"}', status=201)

        with override_settings(
            BREVO_API_KEY="xkeysib-test-key",
            BREVO_API_URL="https://api.brevo.com/v3/smtp/email",
            BREVO_SENDER_EMAIL="",
            DEFAULT_FROM_EMAIL="Setubandha Journal <setubandharesearch@gmail.com>",
        ):
            backend = BrevoEmailBackend(fail_silently=False)
            msg = EmailMessage(
                subject="Test Brevo OTP",
                body="Your OTP is 654321",
                to=["Scholar One <scholar@example.com>"],
            )
            with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                sent = backend.send_messages([msg])

            self.assertEqual(sent, 1)
            self.assertEqual(captured["url"], "https://api.brevo.com/v3/smtp/email")
            self.assertEqual(captured["method"], "POST")
            self.assertEqual(captured["headers"]["api-key"], "xkeysib-test-key")
            self.assertEqual(
                captured["payload"]["sender"],
                {"name": "Setubandha Journal", "email": "setubandharesearch@gmail.com"},
            )
            self.assertEqual(
                captured["payload"]["to"],
                [{"email": "scholar@example.com", "name": "Scholar One"}],
            )
            self.assertEqual(captured["payload"]["subject"], "Test Brevo OTP")
            self.assertEqual(captured["payload"]["textContent"], "Your OTP is 654321")

            # EmailMultiAlternatives with HTML alternative, reply_to, cc, and BREVO_SENDER_EMAIL override
            with override_settings(BREVO_SENDER_EMAIL="Editorial Desk <verified@sanskrit.ac.in>"):
                rich_msg = EmailMultiAlternatives(
                    subject="HTML Test",
                    body="Plain body",
                    to=["student@example.com"],
                    cc=["advisor@example.com"],
                    reply_to=["Reply Person <reply@example.com>"],
                )
                rich_msg.attach_alternative("<p>HTML body</p>", "text/html")
                with patch("urllib.request.urlopen", side_effect=fake_urlopen):
                    sent = backend.send_messages([rich_msg])

                self.assertEqual(sent, 1)
                self.assertEqual(
                    captured["payload"]["sender"],
                    {"name": "Editorial Desk", "email": "verified@sanskrit.ac.in"},
                )
                self.assertEqual(captured["payload"]["cc"], [{"email": "advisor@example.com"}])
                self.assertEqual(
                    captured["payload"]["replyTo"],
                    {"email": "reply@example.com", "name": "Reply Person"},
                )
                self.assertEqual(captured["payload"]["textContent"], "Plain body")
                self.assertEqual(captured["payload"]["htmlContent"], "<p>HTML body</p>")

            # HTTPError with JSON error payload surfaces HTTP status and message
            def fake_http_error(req, timeout=20):
                raise urllib.error.HTTPError(
                    url=req.full_url,
                    code=401,
                    msg="Unauthorized",
                    hdrs={},
                    fp=io.BytesIO(b'{"code": "unauthorized", "message": "Key not found"}'),
                )

            with patch("urllib.request.urlopen", side_effect=fake_http_error):
                with self.assertRaises(RuntimeError) as ctx:
                    backend.send_messages([msg])
                self.assertIn("Brevo API HTTP 401", str(ctx.exception))
                self.assertIn("Key not found", str(ctx.exception))

            silent_backend = BrevoEmailBackend(fail_silently=True)
            with patch("urllib.request.urlopen", side_effect=fake_http_error):
                self.assertEqual(silent_backend.send_messages([msg]), 0)

        # Missing BREVO_API_KEY raises when fail_silently=False and returns 0 when True
        with override_settings(BREVO_API_KEY=""):
            with self.assertRaises(RuntimeError):
                BrevoEmailBackend(fail_silently=False).send_messages([msg])
            self.assertEqual(BrevoEmailBackend(fail_silently=True).send_messages([msg]), 0)

    def test_forgot_password_otp_reset_for_all_roles(self):
        users = [
            User.objects.create_user(
                email="fp_stu@sanskrit.ac.in",
                enrollment_id="CSU2026999",
                full_name="Forgot Student",
                role=User.Role.STUDENT,
                password="OldPassword#123",
                must_set_password=False,
            ),
            User.objects.create_user(
                email="fp_teacher@sanskrit.ac.in",
                full_name="Forgot Teacher",
                role=User.Role.TEACHER,
                password="OldPassword#123",
                must_set_password=False,
            ),
            User.objects.create_user(
                email="fp_admin@sanskrit.ac.in",
                full_name="Forgot Admin",
                role=User.Role.COORDINATOR,
                password="OldPassword#123",
                must_set_password=False,
            ),
        ]

        # Login page shows Forgot password? link
        login_page = self.client.get(reverse("accounts:login"))
        self.assertContains(login_page, reverse("accounts:forgot_password"))
        self.assertContains(login_page, "Forgot password?")

        for idx, (user, identifier) in enumerate(
            [(users[0], "CSU2026999"), (users[1], "fp_teacher@sanskrit.ac.in"), (users[2], "fp_admin@sanskrit.ac.in")]
        ):
            mail.outbox.clear()
            req_resp = self.client.post(reverse("accounts:forgot_password"), {"identifier": identifier})
            self.assertRedirects(req_resp, reverse("accounts:forgot_password_verify"))
            self.assertEqual(len(mail.outbox), 1)
            self.assertEqual(mail.outbox[0].to, [user.email])
            otp_code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)

            # Wrong OTP rejected
            wrong = "000000" if otp_code != "000000" else "111111"
            bad = self.client.post(
                reverse("accounts:forgot_password_verify"),
                {
                    "otp_code": wrong,
                    "new_password1": f"NewStrongPass#{idx}99",
                    "new_password2": f"NewStrongPass#{idx}99",
                },
            )
            self.assertEqual(bad.status_code, 200)
            self.assertContains(bad, "Invalid OTP code")

            # Correct OTP resets password
            new_pw = f"NewStrongPass#{idx}99"
            ok = self.client.post(
                reverse("accounts:forgot_password_verify"),
                {
                    "otp_code": otp_code,
                    "new_password1": new_pw,
                    "new_password2": new_pw,
                },
            )
            self.assertRedirects(ok, reverse("accounts:login"))
            user.refresh_from_db()
            self.assertTrue(user.check_password(new_pw))

            # Can log in immediately with the new password
            login_resp = self.client.post(
                reverse("accounts:login"),
                {"identifier": identifier, "password": new_pw},
            )
            self.assertRedirects(login_resp, reverse("reviews:dashboard"))
            self.client.logout()

    def test_student_self_delete_account_and_role_restrictions(self):
        import os
        import shutil
        import tempfile

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        from reviews.models import Submission, SubmissionVersion

        media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_dir, ignore_errors=True)

        with override_settings(MEDIA_ROOT=media_dir):
            student = User.objects.create_user(
                email="del_stu@sanskrit.ac.in",
                full_name="Delete Me Scholar",
                enrollment_id="CSU2026777",
                role=User.Role.STUDENT,
                password="Password#123",
                must_set_password=False,
            )
            other_student = User.objects.create_user(
                email="keep_stu@sanskrit.ac.in",
                full_name="Keep Scholar",
                enrollment_id="CSU2026778",
                role=User.Role.STUDENT,
                password="Password#123",
                must_set_password=False,
            )
            teacher = User.objects.create_user(
                email="no_del_tea@sanskrit.ac.in",
                full_name="Prof. Keep",
                role=User.Role.TEACHER,
                password="Password#123",
                must_set_password=False,
            )
            coordinator = User.objects.create_user(
                email="no_del_adm@sanskrit.ac.in",
                full_name="Admin Keep",
                role=User.Role.COORDINATOR,
                password="Password#123",
                must_set_password=False,
            )

            # Owned submission with uploaded PDF file
            owned_sub = Submission.objects.create(student=student, title="Owned Paper To Delete")
            owned_ver = SubmissionVersion.objects.create(
                submission=owned_sub,
                version_number=1,
                pdf_file=SimpleUploadedFile("owned.pdf", b"%PDF-1.4\n%owned\n%%EOF", content_type="application/pdf"),
                uploaded_by=student,
            )
            owned_path = owned_ver.pdf_file.path
            self.assertTrue(os.path.exists(owned_path))

            # Another student's submission where `student` is a co-author (must survive)
            shared_sub = Submission.objects.create(student=other_student, title="Shared Paper To Keep")
            shared_sub.co_authors.add(student)

            # Teacher and coordinator do NOT see Delete My Account and receive 403 on POST
            for staff_user in (teacher, coordinator):
                self.client.force_login(staff_user)
                prof = self.client.get(reverse("accounts:profile"))
                self.assertNotContains(prof, "Delete My Account")
                deny = self.client.post(reverse("accounts:delete_account"), {"password": "Password#123"})
                self.assertEqual(deny.status_code, 403)
                self.assertTrue(User.objects.filter(pk=staff_user.pk).exists())

            # Student sees Delete My Account, GET is 405, wrong password keeps account
            self.client.force_login(student)
            stu_prof = self.client.get(reverse("accounts:profile"))
            self.assertContains(stu_prof, "Delete My Account")
            self.assertEqual(self.client.get(reverse("accounts:delete_account")).status_code, 405)

            bad = self.client.post(reverse("accounts:delete_account"), {"password": "WrongPassword#1"})
            self.assertEqual(bad.status_code, 200)
            self.assertContains(bad, "Incorrect password")
            self.assertTrue(User.objects.filter(pk=student.pk).exists())

            # Correct password deletes student, owned submission + file, logs out, and preserves shared paper
            ok = self.client.post(reverse("accounts:delete_account"), {"password": "Password#123"})
            self.assertRedirects(ok, reverse("accounts:login"))
            self.assertFalse(ok.wsgi_request.user.is_authenticated)
            self.assertFalse(User.objects.filter(pk=student.pk).exists())
            self.assertFalse(Submission.objects.filter(pk=owned_sub.pk).exists())
            self.assertFalse(os.path.exists(owned_path))
            shared_sub.refresh_from_db()
            self.assertEqual(shared_sub.co_authors.count(), 0)
            self.assertTrue(User.objects.filter(pk=other_student.pk).exists())

    def test_ta_invite_registration_all_papers_commenting_and_decision_restrictions(self):
        import json
        import shutil
        import tempfile

        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings

        from reviews.models import ReviewFeedback, Submission, SubmissionVersion

        from .utils import get_ta_invite_token

        mail.outbox.clear()
        token = get_ta_invite_token()
        invite_url = reverse("accounts:register_ta", args=[token])

        # Invite URL is hidden from public login/register pages and invalid token returns 404
        self.assertNotContains(self.client.get(reverse("accounts:login")), "ta-invite")
        self.assertNotContains(self.client.get(reverse("accounts:register")), "ta-invite")
        self.assertEqual(self.client.get(reverse("accounts:register_ta", args=["wrong-token"])).status_code, 404)

        media_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_dir, ignore_errors=True)

        with override_settings(MEDIA_ROOT=media_dir):
            coord = User.objects.create_user(
                email="coord_ta@sanskrit.ac.in",
                full_name="Coord TA Test",
                password="Password#123",
                role=User.Role.COORDINATOR,
                must_set_password=False,
            )
            stu1 = User.objects.create_user(
                email="stu1_ta@sanskrit.ac.in",
                full_name="Scholar One",
                password="Password#123",
                role=User.Role.STUDENT,
                must_set_password=False,
            )
            stu2 = User.objects.create_user(
                email="stu2_ta@sanskrit.ac.in",
                full_name="Scholar Two",
                password="Password#123",
                role=User.Role.STUDENT,
                must_set_password=False,
            )

            sub1 = Submission.objects.create(student=stu1, title="Active Paper One", status=Submission.Status.UNDER_REVIEW)
            v1 = SubmissionVersion.objects.create(
                submission=sub1,
                version_number=1,
                pdf_file=SimpleUploadedFile("s1.pdf", b"%PDF-1.4\n%s1\n%%EOF", content_type="application/pdf"),
                uploaded_by=stu1,
            )
            sub2 = Submission.objects.create(student=stu2, title="Approved Paper Two", status=Submission.Status.APPROVED)
            SubmissionVersion.objects.create(
                submission=sub2,
                version_number=1,
                pdf_file=SimpleUploadedFile("s2.pdf", b"%PDF-1.4\n%s2\n%%EOF", content_type="application/pdf"),
                uploaded_by=stu2,
            )

            # Coordinator sees Copy TA Invite Link + URL; Student does NOT
            self.client.force_login(coord)
            coord_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(coord_dash, "Copy TA Invite Link")
            self.assertContains(coord_dash, invite_url)

            self.client.force_login(stu1)
            stu_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertNotContains(stu_dash, "Copy TA Invite Link")
            self.assertNotContains(stu_dash, token)
            self.client.post(reverse("accounts:logout"))

            # TA registers via permanent invite URL and verifies OTP
            resp = self.client.post(
                invite_url,
                {
                    "full_name": "TA Helper",
                    "email": "ta_helper@example.com",
                    "department_or_domain": "Vyakarana",
                    "password1": "Setubandha#2026",
                    "password2": "Setubandha#2026",
                },
            )
            self.assertRedirects(resp, reverse("accounts:register_ta_verify"))
            ta = User.objects.get(email="ta_helper@example.com")
            self.assertFalse(ta.is_active)
            self.assertEqual(ta.role, User.Role.TA)
            otp_code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)

            ok = self.client.post(reverse("accounts:register_ta_verify"), {"otp_code": otp_code})
            self.assertRedirects(ok, reverse("reviews:dashboard"))
            ta.refresh_from_db()
            self.assertTrue(ta.is_active)

            # TA sees ALL papers (Active & Approved tabs) across all students
            active_dash = self.client.get(reverse("reviews:dashboard"))
            self.assertContains(active_dash, "TA Dashboard")
            self.assertContains(active_dash, "Active Paper One")
            approved_dash = self.client.get(reverse("reviews:dashboard") + "?tab=approved")
            self.assertContains(approved_dash, "Approved Paper Two")

            # TA can open detail, does NOT see Submit Decision, and can post public & internal comments
            detail = self.client.get(reverse("reviews:submission_detail", args=[sub1.pk]))
            self.assertEqual(detail.status_code, 200)
            self.assertNotContains(detail, "Submit Decision")
            self.assertContains(detail, "Pin Comment")
            self.assertContains(detail, "Faculty-only note")

            pub_comment = self.client.post(
                reverse("reviews:add_comment", args=[sub1.pk]),
                {"version_number": "1", "page_ref": "p. 1", "body": "TA public feedback.", "is_internal": False},
            )
            self.assertRedirects(pub_comment, reverse("reviews:submission_detail", args=[sub1.pk]) + "?v=1")
            int_comment = self.client.post(
                reverse("reviews:add_comment", args=[sub1.pk]),
                {"version_number": "1", "page_ref": "p. 2", "body": "TA internal note.", "is_internal": True},
            )
            self.assertRedirects(int_comment, reverse("reviews:submission_detail", args=[sub1.pk]) + "?v=1")
            self.assertTrue(sub1.comments.filter(author=ta, is_internal=True).exists())

            # TA can create PDF highlight/pin annotation and reply
            list_url = reverse("reviews:version_annotations_api", args=[sub1.pk, v1.id])
            ann_resp = self.client.post(
                list_url,
                data=json.dumps(
                    {
                        "annotation_type": "pin",
                        "color": "blue",
                        "page_number": 1,
                        "rects": [{"x": 0.3, "y": 0.4, "w": 0, "h": 0}],
                        "body": "TA pinned note.",
                        "is_internal": True,
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(ann_resp.status_code, 201)
            ann_id = ann_resp.json()["annotation"]["id"]
            self.assertTrue(ann_resp.json()["annotation"]["is_internal"])

            reply_resp = self.client.post(
                reverse("reviews:annotation_reply_api", args=[sub1.pk, ann_id]),
                data=json.dumps({"body": "Follow-up reply from TA."}),
                content_type="application/json",
            )
            self.assertEqual(reply_resp.status_code, 201)

            # TA does NOT see Delete My Account and is strictly blocked (403) from decisions & admin/student actions
            self.assertNotContains(self.client.get(reverse("accounts:profile")), "Delete My Account")
            self.assertEqual(
                self.client.post(
                    reverse("reviews:submit_review", args=[sub1.pk]),
                    {"recommendation": ReviewFeedback.Recommendation.APPROVE},
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    reverse("reviews:submit_review", args=[sub1.pk]),
                    {"recommendation": ReviewFeedback.Recommendation.NEEDS_REVIEW},
                ).status_code,
                403,
            )
            self.assertEqual(self.client.get(reverse("reviews:assign_reviewers", args=[sub1.pk])).status_code, 403)
            self.assertEqual(self.client.get(reverse("reviews:submission_create")).status_code, 403)
            self.assertEqual(self.client.get(reverse("reviews:export_progress_csv")).status_code, 403)
            self.assertEqual(self.client.post(reverse("accounts:delete_account"), {"password": "Setubandha#2026"}).status_code, 403)
            self.assertEqual(ReviewFeedback.objects.filter(submission=sub1).count(), 0)
            self.assertTrue(User.objects.filter(pk=ta.pk).exists())

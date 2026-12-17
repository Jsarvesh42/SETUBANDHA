import io
import re

from django.core import mail
from django.test import TestCase
from django.urls import reverse

from .models import EmailOTP, User
from .utils import import_students_from_csv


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

    def test_student_and_staff_portal_switcher_and_role_guard(self):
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

        # Default is Student Login with link to Staff Login
        resp = self.client.get(reverse("accounts:login"))
        self.assertContains(resp, "Student Login")
        self.assertContains(resp, "?portal=staff")

        # Staff Login mode has link back to Student Login
        resp = self.client.get(f"{reverse('accounts:login')}?portal=staff")
        self.assertContains(resp, "Staff Login")
        self.assertContains(resp, "?portal=student")

        # Teacher blocked on student portal with one-click switch URL
        resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": teacher.email, "password": "Password#123", "portal": "student"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)
        self.assertContains(resp, "Switch to Staff Login")
        self.assertContains(resp, "portal=staff")

        # Teacher allowed on staff portal and sets portal cookie
        resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": teacher.email, "password": "Password#123", "portal": "staff"},
        )
        self.assertRedirects(resp, reverse("reviews:dashboard"))
        self.assertEqual(self.client.cookies["setubandha_portal"].value, "staff")
        self.client.post(reverse("accounts:logout"))

        # Returning user with staff cookie lands on Staff Login by default
        resp = self.client.get(reverse("accounts:login"))
        self.assertContains(resp, "Staff Login")

        # Student blocked on staff portal
        resp = self.client.post(
            reverse("accounts:login"),
            {"identifier": student.enrollment_id, "password": "Password#123", "portal": "staff"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.wsgi_request.user.is_authenticated)

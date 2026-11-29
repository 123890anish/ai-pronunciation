"""
Django Tests for User Accounts, Registration, Login, and Authorization.
"""
import re
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.test import Client, TestCase, override_settings
from django.urls import reverse


class AccountsTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.register_url = reverse("register")
        self.login_url = reverse("login")
        self.logout_url = reverse("logout")
        self.dashboard_url = reverse("dashboard")

    def test_user_registration_success(self):
        response = self.client.post(self.register_url, {
            "username": "student1",
            "email": "student1@example.com",
            "password": "SecurePassword123!",
            "password_confirmation": "SecurePassword123!",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username="student1").exists())

    def test_registration_duplicate_email(self):
        User.objects.create_user(username="existing", email="duplicate@example.com", password="Password123!")
        response = self.client.post(self.register_url, {
            "username": "newuser",
            "email": "duplicate@example.com",
            "password": "Password123!",
            "password_confirmation": "Password123!",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response, "form", "email", "An account with this email address already exists.")

    def test_registration_password_mismatch(self):
        response = self.client.post(self.register_url, {
            "username": "mismatch",
            "email": "mismatch@example.com",
            "password": "Password123!",
            "password_confirmation": "DifferentPass!",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFormError(response, "form", "password_confirmation", "Passwords do not match.")

    def test_login_and_logout(self):
        user = User.objects.create_user(username="activeuser", email="active@example.com", password="ValidPassword123!")
        # Attempt login
        login_resp = self.client.post(self.login_url, {
            "username": "activeuser",
            "password": "ValidPassword123!",
        })
        self.assertRedirects(login_resp, self.dashboard_url)

        # Logout
        logout_resp = self.client.get(self.logout_url)
        self.assertRedirects(logout_resp, self.login_url)

    def test_unauthenticated_dashboard_redirects_to_login(self):
        response = self.client.get(self.dashboard_url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_password_reset_via_email_flow(self):
        user = User.objects.create_user(
            username="resetuser",
            email="resetuser@example.com",
            password="OldPassword123!",
        )
        mail.outbox.clear()

        # Avoid Django 5.1 + Python 3.14 test context copy() issue during template_rendered signal
        with patch("django.test.utils.template_rendered.send", return_value=[]):
            resp = self.client.post(
                reverse("password_reset"),
                {"email": "resetuser@example.com"},
            )
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp.url, reverse("password_reset_done"))
            self.assertEqual(len(mail.outbox), 1)
            self.assertEqual(mail.outbox[0].to, ["resetuser@example.com"])

            body = mail.outbox[0].body
            match = re.search(r"(/accounts/reset/[^\s]+)", body)
            self.assertIsNotNone(match, f"Reset link missing in email body: {body}")
            confirm_path = match.group(1)

            confirm_get = self.client.get(confirm_path)
            post_url = (
                confirm_get.url
                if confirm_get.status_code == 302
                else confirm_path
            )
            confirm_resp = self.client.post(
                post_url,
                {
                    "new_password1": "NewSecurePassword456!",
                    "new_password2": "NewSecurePassword456!",
                },
            )
            self.assertEqual(confirm_resp.status_code, 302)
            self.assertEqual(confirm_resp.url, reverse("password_reset_complete"))

        user.refresh_from_db()
        self.assertTrue(user.check_password("NewSecurePassword456!"))
        self.assertFalse(user.check_password("OldPassword123!"))

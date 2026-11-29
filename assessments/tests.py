"""
Django Tests for Assessments, User Isolation, Models, and LLM Scoring.
"""

from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from assessments.models import Assessment
from llm.scoring import evaluate_scores_with_llm


class AssessmentIsolationTestCase(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            username="usera", email="a@example.com", password="PasswordA123!"
        )
        self.user_b = User.objects.create_user(
            username="userb", email="b@example.com", password="PasswordB123!"
        )

        self.assessment_a = Assessment.objects.create(
            user=self.user_a,
            status="COMPLETED",
            original_transcript="I has a book.",
            corrected_sentence="I have a book.",
            feedback="Subject-verb agreement: 'I' takes 'have'.",
            grammar_score=75.0,
            pronunciation_score=80.0,
            fluency_score=85.0,
            overall_score=79.5,
        )

        self.client_a = Client()
        self.client_a.login(username="usera", password="PasswordA123!")

        self.client_b = Client()
        self.client_b.login(username="userb", password="PasswordB123!")

    def test_owner_can_view_own_assessment_result(self):
        url = reverse("assessment_result", kwargs={"pk": self.assessment_a.id})
        response = self.client_a.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "I have a book.")

    def test_user_b_cannot_view_user_a_assessment_isolation(self):
        """User B must receive 404 Not Found when attempting to access User A's record."""
        url = reverse("assessment_result", kwargs={"pk": self.assessment_a.id})
        response = self.client_b.get(url)
        self.assertEqual(response.status_code, 404)

    def test_user_b_cannot_delete_user_a_assessment(self):
        url = reverse("assessment_delete", kwargs={"pk": self.assessment_a.id})
        response = self.client_b.post(url)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Assessment.objects.filter(pk=self.assessment_a.id).exists())

    @patch("assessments.services.check_ollama_health", return_value={"ok": False})
    def test_empty_dashboard_state(self, _mock_health):
        response = self.client_b.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You haven't submitted any speech recordings yet")

    def test_history_page_user_filtering(self):
        url = reverse("assessment_history")
        response_a = self.client_a.get(url)
        self.assertEqual(response_a.status_code, 200)
        self.assertEqual(len(response_a.context["page_obj"]), 1)

        response_b = self.client_b.get(url)
        self.assertEqual(response_b.status_code, 200)
        self.assertEqual(len(response_b.context["page_obj"]), 0)

    def test_esp32_sentence_requires_api_key(self):
        response = self.client_a.get(reverse("api_esp32_sentence"))
        self.assertEqual(response.status_code, 401)

    def test_esp32_sentence_returns_latest_completed_sentence(self):
        with patch(
            "assessments.views.get_config",
            return_value=SimpleNamespace(esp32_api_key="test-esp32-key"),
        ):
            response = self.client_a.get(
                reverse("api_esp32_sentence"),
                HTTP_X_ESP32_API_KEY="test-esp32-key",
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["sentence"], "I have a book.")

    @patch(
        "llm.scoring.query_llm",
        return_value='{"grammar_score": 85, "pronunciation_score": 80, "fluency_score": 90, "overall_score": 85}',
    )
    def test_evaluate_scores_with_llm(self, _mock_llm):
        mock_config = SimpleNamespace(
            assessment=SimpleNamespace(
                grammar_correction_enabled=True,
                pronunciation_scoring_enabled=True,
                fluency_scoring_enabled=True,
            ),
            scoring=SimpleNamespace(
                grammar_weight=40,
                pronunciation_weight=30,
                fluency_weight=30,
            ),
        )
        with patch("llm.scoring.get_config", return_value=mock_config):
            scores = evaluate_scores_with_llm("I has a book.", "I have a book.")

        self.assertEqual(scores["grammar_score"], 85.0)
        self.assertEqual(scores["pronunciation_score"], 80.0)
        self.assertEqual(scores["fluency_score"], 90.0)
        self.assertEqual(scores["overall_score"], 85.0)

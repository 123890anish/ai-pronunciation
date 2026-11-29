"""Unit tests for MongoDB Atlas service layer and verify_mongodb management command."""

from __future__ import annotations

import os
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from assessments.models import Assessment
from db.mongo import (
    delete_assessment_from_mongo,
    get_mongo_db_name,
    is_mongo_configured,
    run_crud_smoke_test,
    sync_assessment_to_mongo,
    sync_user_to_mongo,
)


class _FakeCollection:
    def __init__(self) -> None:
        self.docs: list[dict] = []

    def create_index(self, *args, **kwargs):
        return None

    def insert_one(self, doc: dict):
        copy_doc = dict(doc)
        copy_doc.setdefault("_id", f"oid-{len(self.docs) + 1}")
        self.docs.append(copy_doc)
        return SimpleNamespace(inserted_id=copy_doc["_id"])

    def find_one(self, query: dict):
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                return dict(doc)
        return None

    def update_one(self, query: dict, update: dict, upsert: bool = False):
        fields = update.get("$set", {})
        for doc in self.docs:
            if all(doc.get(k) == v for k, v in query.items()):
                doc.update(fields)
                return SimpleNamespace(matched_count=1, modified_count=1)
        if upsert:
            new_doc = dict(query)
            new_doc.update(fields)
            self.docs.append(new_doc)
            return SimpleNamespace(matched_count=0, modified_count=0)
        return SimpleNamespace(matched_count=0, modified_count=0)

    def delete_one(self, query: dict):
        for idx, doc in enumerate(self.docs):
            if all(doc.get(k) == v for k, v in query.items()):
                self.docs.pop(idx)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)


class _FakeDatabase(dict):
    def __getitem__(self, name: str) -> _FakeCollection:
        if name not in self:
            self[name] = _FakeCollection()
        return super().__getitem__(name)


class MongoServiceLayerTests(TestCase):
    def test_is_mongo_configured_rejects_placeholders(self):
        with patch.dict(os.environ, {"MONGO_URI": ""}, clear=False):
            self.assertFalse(is_mongo_configured())
        with patch.dict(
            os.environ,
            {"MONGO_URI": "mongodb+srv://<username>:<password>@<cluster-url>/"},
            clear=False,
        ):
            self.assertFalse(is_mongo_configured())
        with patch.dict(
            os.environ,
            {"MONGO_URI": "mongodb+srv://appuser:secret@cluster0.example.mongodb.net/"},
            clear=False,
        ):
            self.assertTrue(is_mongo_configured())

    def test_get_mongo_db_name_precedence(self):
        with patch.dict(
            os.environ,
            {
                "MONGO_URI": "mongodb+srv://user:pass@cluster.mongodb.net/uri_db?retryWrites=true",
                "MONGO_DB_NAME": "explicit_db",
            },
            clear=False,
        ):
            self.assertEqual(get_mongo_db_name(), "explicit_db")

        with patch.dict(
            os.environ,
            {
                "MONGO_URI": "mongodb+srv://user:pass@cluster.mongodb.net/uri_db?retryWrites=true",
                "MONGO_DB_NAME": "",
            },
            clear=False,
        ):
            self.assertEqual(get_mongo_db_name(), "uri_db")

    def test_sync_user_assessment_and_crud_smoke(self):
        fake_db = _FakeDatabase()
        user = User.objects.create_user(
            username="mongouser", email="mongo@example.com", password="PasswordM123!"
        )
        assessment = Assessment.objects.create(
            user=user,
            status="COMPLETED",
            original_transcript="I goes home.",
            corrected_sentence="I went home.",
            grammar_score=80.0,
            overall_score=80.0,
        )

        with (
            patch.dict(
                os.environ,
                {"MONGO_URI": "mongodb+srv://u:p@cluster0.mongodb.net/testdb"},
                clear=False,
            ),
            patch("db.mongo.get_database", return_value=fake_db),
        ):
            self.assertTrue(sync_user_to_mongo(user))
            self.assertTrue(sync_assessment_to_mongo(assessment))

            user_doc = fake_db["users"].find_one({"user_id": user.pk})
            self.assertIsNotNone(user_doc)
            self.assertEqual(user_doc["email"], "mongo@example.com")
            self.assertEqual(user_doc["password_hash"], user.password)

            assm_doc = fake_db["assessments"].find_one({"assessment_id": assessment.pk})
            self.assertIsNotNone(assm_doc)
            self.assertEqual(assm_doc["corrected_sentence"], "I went home.")

            smoke = run_crud_smoke_test()
            self.assertTrue(smoke["read_ok"])
            self.assertTrue(smoke["update_ok"])
            self.assertEqual(smoke["deleted_count"], 1)

            self.assertTrue(delete_assessment_from_mongo(assessment.pk))
            self.assertIsNone(
                fake_db["assessments"].find_one({"assessment_id": assessment.pk})
            )

    def test_verify_mongodb_command_errors_when_unconfigured(self):
        with patch("assessments.management.commands.verify_mongodb.is_mongo_configured", return_value=False):
            with self.assertRaises(CommandError):
                call_command("verify_mongodb")

    def test_verify_mongodb_command_sync_and_crud(self):
        user = User.objects.create_user(
            username="cmduser", email="cmd@example.com", password="PasswordC123!"
        )
        Assessment.objects.create(user=user, status="PENDING")
        out = StringIO()

        with (
            patch("assessments.management.commands.verify_mongodb.is_mongo_configured", return_value=True),
            patch(
                "assessments.management.commands.verify_mongodb.ping_mongodb",
                return_value={"ok": True, "database": "pronunciation_assessment", "collections": []},
            ),
            patch(
                "assessments.management.commands.verify_mongodb.run_crud_smoke_test",
                return_value={
                    "inserted_id": "abc123",
                    "read_ok": True,
                    "update_ok": True,
                    "deleted_count": 1,
                },
            ),
            patch("assessments.management.commands.verify_mongodb.sync_user_to_mongo", return_value=True) as mock_sync_u,
            patch("assessments.management.commands.verify_mongodb.sync_assessment_to_mongo", return_value=True) as mock_sync_a,
        ):
            call_command("verify_mongodb", "--sync", stdout=out)

        output = out.getvalue()
        self.assertIn("Connected to MongoDB Atlas", output)
        self.assertIn("CRUD check passed", output)
        self.assertIn("Synced 1 user(s) and 1 assessment(s)", output)
        self.assertEqual(mock_sync_u.call_count, 1)
        self.assertEqual(mock_sync_a.call_count, 1)

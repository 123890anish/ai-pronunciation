"""
Management command to verify MongoDB Atlas connectivity, run basic CRUD checks,
and optionally backfill existing users and assessments into MongoDB Atlas.
"""

from __future__ import annotations

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError

from assessments.models import Assessment
from db.mongo import (
    is_mongo_configured,
    ping_mongodb,
    run_crud_smoke_test,
    sync_assessment_to_mongo,
    sync_user_to_mongo,
)


class Command(BaseCommand):
    help = "Verify MongoDB Atlas connection, test CRUD operations, and optionally sync existing data."

    def add_arguments(self, parser):
        parser.add_argument(
            "--sync",
            action="store_true",
            help="Sync all existing User and Assessment records from Django's default DB to MongoDB Atlas.",
        )
        parser.add_argument(
            "--skip-crud",
            action="store_true",
            help="Skip the temporary _connection_checks create/read/update/delete test.",
        )

    def handle(self, *args, **options):
        if not is_mongo_configured():
            raise CommandError(
                "MONGO_URI is not configured with a valid MongoDB URI in .env or environment."
            )

        try:
            ping_info = ping_mongodb()
        except Exception as exc:
            raise CommandError(f"MongoDB Atlas connection failed: {exc}") from exc

        if not ping_info.get("ok"):
            raise CommandError("MongoDB Atlas ping did not return ok=1.")

        self.stdout.write(
            self.style.SUCCESS(
                f"Connected to MongoDB Atlas (database: {ping_info['database']})"
            )
        )

        if not options["skip_crud"]:
            try:
                crud_res = run_crud_smoke_test()
            except Exception as exc:
                raise CommandError(f"MongoDB CRUD verification failed: {exc}") from exc

            if not (
                crud_res.get("read_ok")
                and crud_res.get("update_ok")
                and crud_res.get("deleted_count") == 1
            ):
                raise CommandError(f"Unexpected CRUD verification result: {crud_res}")

            self.stdout.write(
                self.style.SUCCESS(
                    f"CRUD check passed (inserted_id={crud_res['inserted_id']}, deleted=1)"
                )
            )

        if options["sync"]:
            users_synced = 0
            for user in User.objects.all().iterator():
                if sync_user_to_mongo(user):
                    users_synced += 1

            assessments_synced = 0
            for assessment in Assessment.objects.select_related("user").all().iterator():
                if sync_assessment_to_mongo(assessment):
                    assessments_synced += 1

            self.stdout.write(
                self.style.SUCCESS(
                    f"Synced {users_synced} user(s) and {assessments_synced} assessment(s) to MongoDB Atlas."
                )
            )

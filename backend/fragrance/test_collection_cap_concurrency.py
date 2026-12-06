"""The collection cap holds under parallel writers, on the suite's real PostgreSQL."""

import threading
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from .llm import generate_preference_profile
from .models import Fragrance
from .services import import_collection_from_csv

CAP = 5

_VALID_PROFILE_RESPONSE = {
    "loved_notes": "oud, amber",
    "liked_notes": "citrus",
    "disliked_notes": "aquatic",
    "owns_list": ["Aventus"],
    "search_angle_1": "niche oud fragrances",
    "search_angle_2": "amber fragrances 2026",
}


class _FakeProvider:
    def __init__(self, *, response: dict) -> None:
        self.response = response
        self.calls: list[dict] = []

    def generate_structured(self, *, prompt: str, tool_name: str, description: str, schema: dict, max_tokens: int) -> dict:
        self.calls.append({"prompt": prompt})
        return self.response


def _csv(*, prefix: str, rows: int) -> str:
    lines = [f"{prefix} {i},own,H,x" for i in range(rows)]
    return "fragrance,status,house,notes\n" + "\n".join(lines) + "\n"


def _in_parallel(*, workers: int, target) -> list:
    barrier = threading.Barrier(workers)
    outcomes: list = [None] * workers

    def run(index: int) -> None:
        try:
            barrier.wait(timeout=10)
            outcomes[index] = target(index)
        except Exception as exc:
            outcomes[index] = exc
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return outcomes


class ParallelCollectionWriteTests(TransactionTestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(username="dave", password="x")
        for target in (
            "fragrance.services.MAX_COLLECTION_SIZE",
            "fragrance.views.MAX_COLLECTION_SIZE",
            "fragrance.serializers.MAX_COLLECTION_SIZE",
        ):
            patcher = patch(target, CAP)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_parallel_imports_cannot_exceed_the_cap(self) -> None:
        outcomes = _in_parallel(
            workers=3,
            target=lambda i: import_collection_from_csv(
                user=self.user, file_obj=StringIO(_csv(prefix=f"Worker{i}", rows=CAP))
            ),
        )

        self.assertEqual(Fragrance.objects.filter(user=self.user).count(), CAP)
        self.assertEqual(sum(1 for o in outcomes if isinstance(o, dict)), 1)
        self.assertEqual(sum(1 for o in outcomes if isinstance(o, ValueError)), 2)

    def test_parallel_api_creates_cannot_exceed_the_cap(self) -> None:
        for i in range(CAP - 1):
            Fragrance.objects.create(user=self.user, name=f"Seed {i}", house="H", status="own")

        def post(index: int) -> int:
            client = APIClient()
            client.force_authenticate(user=self.user)
            return client.post(
                "/api/v1/collection/",
                {"name": f"Racer {index}", "house": "H", "status": "own", "notes": ""},
                format="json",
            ).status_code

        outcomes = _in_parallel(workers=4, target=post)

        self.assertEqual(Fragrance.objects.filter(user=self.user).count(), CAP)
        self.assertEqual(sorted(outcomes), [201, 400, 400, 400])

    def test_parallel_imports_of_one_identity_create_it_once(self) -> None:
        outcomes = _in_parallel(
            workers=3,
            target=lambda i: import_collection_from_csv(
                user=self.user, file_obj=StringIO(_csv(prefix="Same", rows=1))
            ),
        )

        self.assertEqual(Fragrance.objects.filter(user=self.user, name="Same 0").count(), 1)
        self.assertTrue(all(isinstance(o, dict) for o in outcomes), outcomes)


class CollectionCapBackstopTests(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(username="dave", password="x")
        self.other = User.objects.create_user(username="frank", password="x")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _upload(self, *, text: str):
        upload = SimpleUploadedFile("c.csv", text.encode(), content_type="text/csv")
        return self.client.post("/api/v1/import/", {"file": upload}, format="multipart")

    def test_the_profile_prompt_never_carries_more_than_the_cap(self) -> None:
        for i in range(4):
            Fragrance.objects.create(user=self.user, name=f"Mine {i}", house="H", status="own")
        Fragrance.objects.create(user=self.other, name="Theirs", house="H", status="own")
        provider = _FakeProvider(response=_VALID_PROFILE_RESPONSE)
        run = self.user.recommendation_runs.create(status="running")

        with patch("fragrance.llm.MAX_COLLECTION_SIZE", 2):
            generate_preference_profile(user_id=self.user.id, run_id=run.id, provider=provider)

        prompt = provider.calls[0]["prompt"]
        self.assertIn("Mine 0", prompt)
        self.assertIn("Mine 1", prompt)
        self.assertNotIn("Mine 2", prompt)
        self.assertNotIn("Theirs", prompt)

    def test_an_import_with_too_many_data_rows_is_refused_whole(self) -> None:
        with patch("fragrance.services.MAX_IMPORT_DATA_ROWS", 3):
            with self.assertRaises(ValueError) as caught:
                import_collection_from_csv(user=self.user, file_obj=StringIO(_csv(prefix="R", rows=4)))
            ok = import_collection_from_csv(user=self.user, file_obj=StringIO(_csv(prefix="S", rows=3)))

        self.assertIn("more than 3 data rows", str(caught.exception))
        self.assertEqual(ok["created"], 3)
        self.assertEqual(Fragrance.objects.filter(user=self.user).count(), 3)

    def test_the_row_cap_counts_repeated_update_rows_too(self) -> None:
        text = "fragrance,status,house,notes\n" + "A,own,H,x\n" * 4
        with patch("fragrance.services.MAX_IMPORT_DATA_ROWS", 3):
            response = self._upload(text=text)
        self.assertEqual(response.status_code, 400)
        self.assertIn("data rows", response.json()["detail"])
        self.assertEqual(Fragrance.objects.filter(user=self.user).count(), 0)

    def test_a_racing_duplicate_during_import_answers_409(self) -> None:
        with patch("fragrance.views.import_collection_from_csv", side_effect=IntegrityError("dup")):
            response = self._upload(text=_csv(prefix="A", rows=1))
        self.assertEqual(response.status_code, 409)

    def test_import_requires_authentication(self) -> None:
        response = APIClient().post("/api/v1/import/", {}, format="multipart")
        self.assertIn(response.status_code, (401, 403))

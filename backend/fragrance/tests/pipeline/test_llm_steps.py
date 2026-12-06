from django.contrib.auth.models import User
from django.test import TestCase
from fragrance.llm import (
    CandidateCountError,
    generate_email_content,
    select_candidates,
    select_replacement,
)
from fragrance.models import PreferenceProfile, Recommendation, RecommendationRun
from fragrance.tests.support.llm_fakes import _FakeProvider


class GenerateEmailContentTests(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(
            username="dave", password="hal-9000"
        )
        self.profile = PreferenceProfile.objects.create(
            user=self.user,
            loved_notes="oud, amber",
            liked_notes="citrus",
            disliked_notes="aquatic",
            owns_list=[],
            search_angle_1="niche oud fragrances",
            search_angle_2="amber fragrances 2026",
        )
        self.run = RecommendationRun.objects.create(
            user=self.user, profile=self.profile, status="running"
        )

    def _make_confirmed(self, name: str, house: str = "House") -> Recommendation:
        return Recommendation.objects.create(
            user=self.user,
            run=self.run,
            name=name,
            house=house,
            status="confirmed",
            rationale="",
        )

    def test_exact_match_rationale_assignment(self) -> None:
        rec1 = self._make_confirmed(name="Aventus")
        rec2 = self._make_confirmed(name="Bleu de Chanel")
        verified_picks = [
            {"name": "Aventus", "house": "House", "status": "confirmed"},
            {"name": "Bleu de Chanel", "house": "House", "status": "confirmed"},
        ]
        fake_result = {
            "intro": "Welcome back.",
            "rationales": [
                {"name": "Aventus", "rationale": "Smoky and bold."},
                {"name": "Bleu de Chanel", "rationale": "Clean and versatile."},
            ],
        }

        fake_provider = _FakeProvider(response=fake_result)
        generate_email_content(
            user_id=self.user.id, run_id=self.run.id, verified_picks=verified_picks, provider=fake_provider
        )

        rec1.refresh_from_db()
        rec2.refresh_from_db()
        self.assertEqual(rec1.rationale, "Smoky and bold.")
        self.assertEqual(rec2.rationale, "Clean and versatile.")

        self.run.refresh_from_db()
        self.assertEqual(self.run.intro, "Welcome back.")

        # The enum sent to the provider must be the exact confirmed names, in creation order.
        self.assertEqual(len(fake_provider.calls), 1)
        sent_schema = fake_provider.calls[0]["schema"]
        sent_enum = sent_schema["properties"]["rationales"]["items"]["properties"][
            "name"
        ]["enum"]
        self.assertEqual(sent_enum, ["Aventus", "Bleu de Chanel"])

    def test_missing_rationale_logs_warning_and_does_not_raise(self) -> None:
        rec1 = self._make_confirmed(name="Aventus")
        verified_picks = [{"name": "Aventus", "house": "House", "status": "confirmed"}]
        # LLM returns a paraphrased name that doesn't match the enum-constrained rec name.
        fake_result = {
            "intro": "Welcome back.",
            "rationales": [
                {"name": "Aventus Eau de Parfum", "rationale": "Smoky and bold."}
            ],
        }

        fake_provider = _FakeProvider(response=fake_result)
        with self.assertLogs("fragrance.llm", level="WARNING") as logs:
            generate_email_content(
                user_id=self.user.id, run_id=self.run.id,
                verified_picks=verified_picks,
                provider=fake_provider,
            )

        rec1.refresh_from_db()
        self.assertEqual(rec1.rationale, "")
        # Slugs, not raw pick names, are what gets logged.
        self.assertTrue(
            any("aventus" in message for message in logs.output)
        )
        self.assertFalse(
            any("Aventus" in message for message in logs.output)
        )


class CandidateCountValidationTests(TestCase):
    """
    App-level guard for a pre-existing gap: no provider family reliably
    enforces the schema's minItems/maxItems at generation time (confirmed
    unsupported in OpenAI's strict-mode subset for our purposes; unconfirmed
    for Qwen; never enforced for Anthropic even pre-refactor).
    """

    def setUp(self) -> None:
        self.user = User.objects.create_user(username="dave", password="hal-9000")
        self.profile = PreferenceProfile.objects.create(
            user=self.user,
            loved_notes="oud",
            liked_notes="citrus",
            disliked_notes="aquatic",
            owns_list=[],
            search_angle_1="x",
            search_angle_2="y",
        )
        self.pool = [
            {"name": f"Candidate {i}", "house": "H", "source_url": "", "source_count": 1, "excerpt": ""}
            for i in range(7)
        ]

    def _select(self, indices: object) -> tuple[list[dict], list[dict]]:
        return select_candidates(
            user_id=self.user.id,
            profile_id=self.profile.id,
            pool=self.pool,
            provider=_FakeProvider(response={"indices": indices}),
        )

    def test_four_indices_rejected(self) -> None:
        with self.assertRaises(CandidateCountError):
            self._select([0, 1, 2, 3])

    def test_unusable_picks_rejected(self) -> None:
        for bad in (
            [0, 1, 2, 3, 3],
            [0, 1, 2, 3, 7],
            [0, 1, 2, 3, -1],
            [0, 1, 2, 3, "4"],
            [0, True, 2, 3, 4],
            [0, 1, 2, 3, 4.0],
            "01234",
            None,
        ):
            with self.subTest(bad=bad), self.assertRaises(CandidateCountError):
                self._select(bad)

    def test_valid_indices_map_to_pool_entries_in_ranked_order(self) -> None:
        picks, backups = self._select([6, 4, 3, 2, 1, 5])
        self.assertEqual([p["name"] for p in picks], [f"Candidate {i}" for i in (6, 4, 3, 2, 1)])
        self.assertEqual([b["name"] for b in backups], ["Candidate 5", "Candidate 0"])

    def test_unusable_backups_are_skipped_not_fatal(self) -> None:
        with self.assertLogs("fragrance.llm", level="WARNING"):
            picks, backups = self._select([0, 1, 2, 3, 4, 4, 99, "x", 6])
        self.assertEqual(len(picks), 5)
        self.assertEqual([b["name"] for b in backups], ["Candidate 6", "Candidate 5"])

    def test_another_users_profile_is_not_readable(self) -> None:
        other = User.objects.create_user(username="frank", password="x")
        with self.assertRaises(PreferenceProfile.DoesNotExist):
            select_candidates(
                user_id=other.id,
                profile_id=self.profile.id,
                pool=self.pool,
                provider=_FakeProvider(response={"indices": [0, 1, 2, 3, 4]}),
            )

    def test_select_replacement_missing_field_rejected(self) -> None:
        provider = _FakeProvider(response={"name": "Only Has A Name"})
        with self.assertRaises(CandidateCountError):
            select_replacement(
                user_id=self.user.id,
                failed_candidate={"name": "Failed", "house": "Nowhere"},
                search_results=[{"title": "t", "url": "", "content": "c"}],
                profile=self.profile,
                provider=provider,
            )

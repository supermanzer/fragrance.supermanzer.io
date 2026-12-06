"""
Data isolation: the last two pipeline steps look their run up by id AND user, so a run id that
belongs to another account is never read, rated, mailed or modified.
"""

from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from fragrance.llm import generate_email_content, generate_preference_profile
from fragrance.models import FragranceConfig, PreferenceProfile, Recommendation, RecommendationRun
from fragrance.tasks import render_and_send_email
from fragrance.tests.support.llm_fakes import _VALID_PROFILE_RESPONSE, _FakeProvider


class RunScopingTests(TestCase):
    def setUp(self) -> None:
        self.owner = User.objects.create_user(username="dave", email="dave@example.test", password="x")
        self.other = User.objects.create_user(username="frank", email="frank@example.test", password="x")
        FragranceConfig.objects.create(user=self.owner, recipient_email="dave@example.test")
        FragranceConfig.objects.create(user=self.other, recipient_email="frank@example.test")
        profile = PreferenceProfile.objects.create(
            user=self.owner,
            loved_notes="oud",
            liked_notes="citrus",
            disliked_notes="aquatic",
            owns_list=[],
            search_angle_1="a",
            search_angle_2="b",
        )
        self.run = RecommendationRun.objects.create(
            user=self.owner, profile=profile, status="running", intro="Welcome."
        )
        self.pick = Recommendation.objects.create(
            user=self.owner, run=self.run, name="Aventus", house="Creed", status="confirmed", rationale=""
        )

    def test_generate_email_content_for_the_owner_still_writes_the_copy(self) -> None:
        provider = _FakeProvider(
            response={"intro": "Hello.", "rationales": [{"name": "Aventus", "rationale": "Smoky."}]}
        )

        generate_email_content(
            user_id=self.owner.id,
            run_id=self.run.id,
            verified_picks=[{"name": "Aventus", "house": "Creed", "status": "confirmed"}],
            provider=provider,
        )

        self.pick.refresh_from_db()
        self.run.refresh_from_db()
        self.assertEqual(self.pick.rationale, "Smoky.")
        self.assertEqual(self.run.intro, "Hello.")

    def test_generate_email_content_refuses_another_users_run_without_calling_the_model(self) -> None:
        provider = _FakeProvider(response={"intro": "Hijacked.", "rationales": []})

        with self.assertRaises(RecommendationRun.DoesNotExist):
            generate_email_content(
                user_id=self.other.id,
                run_id=self.run.id,
                verified_picks=[{"name": "Aventus", "house": "Creed", "status": "confirmed"}],
                provider=provider,
            )

        self.run.refresh_from_db()
        self.pick.refresh_from_db()
        self.assertEqual(self.run.intro, "Welcome.")
        self.assertEqual(self.pick.rationale, "")

    def test_render_and_send_email_refuses_another_users_run_and_sends_nothing(self) -> None:
        with self.assertRaises(RecommendationRun.DoesNotExist):
            render_and_send_email(user_id=self.other.id, run_id=self.run.id)

        self.assertEqual(mail.outbox, [])
        self.run.refresh_from_db()
        self.assertEqual(self.run.email_html, "")

    def test_render_and_send_email_for_the_owner_still_sends(self) -> None:
        render_and_send_email(user_id=self.owner.id, run_id=self.run.id)

        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["dave@example.test"])

    def test_a_new_profile_is_linked_only_to_the_requesting_users_run(self) -> None:
        provider = _FakeProvider(response=_VALID_PROFILE_RESPONSE)
        own_run = RecommendationRun.objects.create(user=self.other, status="running")

        generate_preference_profile(user_id=self.other.id, run_id=self.run.id, provider=provider)
        self.run.refresh_from_db()
        self.assertEqual(self.run.profile.user_id, self.owner.id)  # the owner's profile, untouched

        profile = generate_preference_profile(user_id=self.other.id, run_id=own_run.id, provider=provider)
        own_run.refresh_from_db()
        self.assertEqual(own_run.profile_id, profile.id)

"""FragranceAdmin: an edit that lands on an existing identity is a form error, not a 500."""

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from fragrance.models import Fragrance


class FragranceAdminIdentityTests(TestCase):
    def setUp(self) -> None:
        self.superuser = User.objects.create_superuser(
            username="hal", email="hal@example.com", password="hal-9000"
        )
        self.owner = User.objects.create_user(username="dave", password="x")
        self.other = User.objects.create_user(username="frank", password="x")
        self.client.force_login(self.superuser)
        self.existing = Fragrance.objects.create(
            user=self.owner, name="Aventus", house="Creed", status="own"
        )
        self.editing = Fragrance.objects.create(
            user=self.owner, name="Bleu de Chanel", house="Chanel", status="own"
        )

    def _post(self, *, fragrance: Fragrance, **overrides: object):
        data: dict = {
            "user": fragrance.user_id,
            "name": fragrance.name,
            "house": fragrance.house,
            "status": fragrance.status,
            "notes": "",
        }
        data.update(overrides)
        url = reverse("admin:fragrance_fragrance_change", args=[fragrance.pk])
        return self.client.post(url, data)

    def _form_errors(self, response) -> list[str]:
        return list(response.context["adminform"].form.non_field_errors())

    def test_renaming_into_an_existing_identity_is_a_form_error(self) -> None:
        response = self._post(fragrance=self.editing, name="Aventus", house="Creed")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._form_errors(response)), 1)
        self.editing.refresh_from_db()
        self.assertEqual(self.editing.name, "Bleu de Chanel")

    def test_a_case_and_accent_variant_of_an_existing_identity_is_refused(self) -> None:
        response = self._post(fragrance=self.editing, name="AVENTUS", house="créed")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._form_errors(response)), 1)

    def test_changing_only_the_house_into_an_existing_identity_is_refused(self) -> None:
        Fragrance.objects.create(user=self.owner, name="Aventus", house="Other House", status="own")
        clash = Fragrance.objects.create(user=self.owner, name="Aventus", house="Third", status="own")

        response = self._post(fragrance=clash, house="Other House")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._form_errors(response)), 1)

    def test_moving_a_row_to_a_user_who_already_has_the_identity_is_refused(self) -> None:
        Fragrance.objects.create(user=self.other, name="Aventus", house="Creed", status="own")

        response = self._post(fragrance=self.existing, user=self.other.pk)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self._form_errors(response)), 1)
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.user_id, self.owner.id)

    def test_a_valid_rename_saves_and_rederives_the_slugs(self) -> None:
        response = self._post(fragrance=self.editing, name="Sauvage", house="Dior")

        self.assertEqual(response.status_code, 302)
        self.editing.refresh_from_db()
        self.assertEqual((self.editing.name, self.editing.name_slug, self.editing.house_slug), ("Sauvage", "sauvage", "dior"))

    def test_saving_a_row_without_changing_its_identity_is_not_flagged_against_itself(self) -> None:
        response = self._post(fragrance=self.existing, notes="still mine")

        self.assertEqual(response.status_code, 302)
        self.existing.refresh_from_db()
        self.assertEqual(self.existing.notes, "still mine")

    def test_another_users_identical_fragrance_is_not_a_clash(self) -> None:
        Fragrance.objects.create(user=self.other, name="Sauvage", house="Dior", status="own")

        response = self._post(fragrance=self.editing, name="Sauvage", house="Dior")

        self.assertEqual(response.status_code, 302)

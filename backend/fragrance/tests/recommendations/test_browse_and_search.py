"""Recommendation A-Z ordering, ?q= filtering, and the grouped /search/ endpoint."""

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from fragrance.models import Fragrance, Recommendation, RecommendationRun


def _pick(
    *, user: User, run: RecommendationRun, name: str, house: str, pick_status: str = "confirmed"
) -> Recommendation:
    return Recommendation.objects.create(
        user=user, run=run, name=name, house=house, status=pick_status, rationale="r"
    )


class BrowseTestBase(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.user = User.objects.create_user(username="a", password="pw12345!")
        self.other = User.objects.create_user(username="b", password="pw12345!")
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        self.run = RecommendationRun.objects.create(user=self.user, status="done")
        self.other_run = RecommendationRun.objects.create(user=self.other, status="done")

    def names(self, *, response, key: str | None = None) -> list[str]:
        data = response.data[key] if key else response.data
        return [row["name"] for row in data]


class RecommendationOrderingTests(BrowseTestBase):
    url = "/api/v1/recommendations/"

    def test_requires_auth(self) -> None:
        self.assertEqual(APIClient().get(self.url).status_code, 401)

    def test_name_ordering_ignores_accent_and_case(self) -> None:
        for name in ["Zest", "Épicée", "bleu", "Ambre"]:
            _pick(user=self.user, run=self.run, name=name, house="H")
        response = self.client.get(self.url, {"ordering": "name"})
        self.assertEqual(self.names(response=response), ["Ambre", "bleu", "Épicée", "Zest"])

    def test_name_ties_break_on_house_then_id(self) -> None:
        first = _pick(user=self.user, run=self.run, name="Same", house="Zed")
        second = _pick(user=self.user, run=self.run, name="Same", house="Amo")
        third = _pick(user=self.user, run=self.run, name="Same", house="Amo EDP")
        response = self.client.get(self.url, {"ordering": "name"})
        self.assertEqual(
            [row["id"] for row in response.data], [second.id, third.id, first.id]
        )

    def test_default_is_newest_run_first(self) -> None:
        newer = RecommendationRun.objects.create(user=self.user, status="done")
        old = _pick(user=self.user, run=self.run, name="Old", house="H")
        new = _pick(user=self.user, run=newer, name="New", house="H")
        for params in ({}, {"ordering": "-date"}, {"ordering": "bogus"}):
            response = self.client.get(self.url, params)
            self.assertEqual([r["id"] for r in response.data], [new.id, old.id])

    def test_replaced_excluded_unless_requested(self) -> None:
        _pick(user=self.user, run=self.run, name="Kept", house="H")
        _pick(user=self.user, run=self.run, name="Gone", house="H", pick_status="replaced")
        self.assertEqual(self.names(response=self.client.get(self.url)), ["Kept"])
        response = self.client.get(self.url, {"include_replaced": "true", "ordering": "name"})
        self.assertEqual(self.names(response=response), ["Gone", "Kept"])

    def test_serializer_shape(self) -> None:
        _pick(user=self.user, run=self.run, name="Shape", house="H")
        row = self.client.get(self.url).data[0]
        self.assertEqual(
            set(row),
            {"id", "run", "run_triggered_at", "name", "house", "status",
             "rationale", "search_source_url", "rating"},
        )
        self.assertEqual(row["run"], self.run.id)

    def test_runs_endpoint_picks_use_same_shape(self) -> None:
        _pick(user=self.user, run=self.run, name="Shape", house="H")
        runs = self.client.get("/api/v1/runs/").data
        runs = runs["results"] if isinstance(runs, dict) else runs
        pick = runs[0]["picks"][0]
        self.assertNotIn("user", pick)
        self.assertNotIn("name_slug", pick)
        self.assertIn("run_triggered_at", pick)


class RecommendationQueryTests(BrowseTestBase):
    url = "/api/v1/recommendations/"

    def test_q_is_accent_insensitive(self) -> None:
        _pick(user=self.user, run=self.run, name="Ombré Leather", house="Tom Ford")
        _pick(user=self.user, run=self.run, name="Other", house="Dior")
        self.assertEqual(
            self.names(response=self.client.get(self.url, {"q": "ombre"})), ["Ombré Leather"]
        )
        self.assertEqual(
            self.names(response=self.client.get(self.url, {"q": "OMBRÉ"})), ["Ombré Leather"]
        )

    def test_q_matches_house_and_multi_token(self) -> None:
        _pick(user=self.user, run=self.run, name="Sauvage", house="Dior")
        _pick(user=self.user, run=self.run, name="Sauvage", house="Other House")
        _pick(user=self.user, run=self.run, name="Fahrenheit", house="Dior")
        self.assertEqual(len(self.client.get(self.url, {"q": "dior"}).data), 2)
        response = self.client.get(self.url, {"q": "dior sauvage"})
        self.assertEqual([r["house"] for r in response.data], ["Dior"])
        self.assertEqual(self.names(response=response), ["Sauvage"])

    def test_q_of_punctuation_matches_nothing(self) -> None:
        _pick(user=self.user, run=self.run, name="Sauvage", house="Dior")
        self.assertEqual(self.client.get(self.url, {"q": "!!"}).data, [])

    def test_other_users_picks_never_appear(self) -> None:
        _pick(user=self.other, run=self.other_run, name="Secret", house="Hidden")
        _pick(user=self.user, run=self.run, name="Mine", house="H")
        for params in ({}, {"ordering": "name"}, {"q": "secret"}, {"q": "hidden"},
                       {"include_replaced": "true"}):
            response = self.client.get(self.url, params)
            self.assertNotIn("Secret", self.names(response=response), params)


class GlobalSearchTests(BrowseTestBase):
    url = "/api/v1/search/"

    def test_requires_auth(self) -> None:
        self.assertEqual(APIClient().get(self.url, {"q": "dior"}).status_code, 401)

    def test_short_missing_and_long_queries_rejected(self) -> None:
        for q in (None, "", " a ", "x" * 101):
            params = {} if q is None else {"q": q}
            self.assertEqual(self.client.get(self.url, params).status_code, 400, q)
        self.assertEqual(self.client.get(self.url, {"q": "ab"}).status_code, 200)
        self.assertEqual(self.client.get(self.url, {"q": "x" * 100}).status_code, 200)

    def test_grouped_results_accent_insensitive_and_no_notes(self) -> None:
        _pick(user=self.user, run=self.run, name="Ombré Nomade", house="Louis Vuitton")
        Fragrance.objects.create(
            user=self.user, name="Ombre Leather", house="Tom Ford", status="own", notes="private"
        )
        Fragrance.objects.create(user=self.user, name="Bleu", house="Chanel", status="own")
        response = self.client.get(self.url, {"q": "ombre"})
        self.assertEqual(self.names(response=response, key="recommendations"), ["Ombré Nomade"])
        self.assertEqual(self.names(response=response, key="collection"), ["Ombre Leather"])
        self.assertEqual(set(response.data["collection"][0]), {"id", "name", "house", "status"})
        self.assertIn("run_triggered_at", response.data["recommendations"][0])

    def test_house_match_and_replaced_excluded(self) -> None:
        _pick(user=self.user, run=self.run, name="One", house="Dior")
        _pick(user=self.user, run=self.run, name="Two", house="Dior", pick_status="replaced")
        Fragrance.objects.create(user=self.user, name="Three", house="Dior", status="like")
        response = self.client.get(self.url, {"q": "dior"})
        self.assertEqual(self.names(response=response, key="recommendations"), ["One"])
        self.assertEqual(self.names(response=response, key="collection"), ["Three"])

    def test_unscoped_results_capped_at_25_and_flagged_truncated(self) -> None:
        for i in range(30):
            _pick(user=self.user, run=self.run, name=f"Scent {i:02d}", house="Hh")
            Fragrance.objects.create(user=self.user, name=f"Frag {i:02d}", house="Hh", status="own")
        response = self.client.get(self.url, {"q": "hh"})
        self.assertEqual(len(response.data["recommendations"]), 25)
        self.assertEqual(len(response.data["collection"]), 25)
        self.assertEqual(response.data["limit"], 25)
        self.assertEqual(response.data["truncated"], {"recommendations": True, "collection": True})

    def test_exactly_at_cap_is_not_truncated(self) -> None:
        for i in range(25):
            _pick(user=self.user, run=self.run, name=f"Scent {i:02d}", house="Hh")
        response = self.client.get(self.url, {"q": "hh"})
        self.assertEqual(len(response.data["recommendations"]), 25)
        self.assertFalse(response.data["truncated"]["recommendations"])

    def test_scoped_search_returns_only_that_list_with_cap_100(self) -> None:
        for i in range(105):
            _pick(user=self.user, run=self.run, name=f"Scent {i:03d}", house="Hh")
        Fragrance.objects.create(user=self.user, name="Frag", house="Hh", status="own")
        recs = self.client.get(self.url, {"q": "hh", "scope": "recommendations"})
        self.assertEqual(len(recs.data["recommendations"]), 100)
        self.assertEqual(recs.data["collection"], [])
        self.assertEqual(recs.data["limit"], 100)
        self.assertEqual(recs.data["truncated"], {"recommendations": True, "collection": False})
        col = self.client.get(self.url, {"q": "hh", "scope": "collection"})
        self.assertEqual(self.names(response=col, key="collection"), ["Frag"])
        self.assertEqual(col.data["recommendations"], [])
        self.assertFalse(col.data["truncated"]["collection"])

    def test_scoped_search_shows_every_match_under_cap(self) -> None:
        for i in range(40):
            Fragrance.objects.create(user=self.user, name=f"Frag {i:02d}", house="Hh", status="own")
        response = self.client.get(self.url, {"q": "hh", "scope": "collection"})
        self.assertEqual(len(response.data["collection"]), 40)
        self.assertFalse(response.data["truncated"]["collection"])

    def test_unknown_scope_rejected(self) -> None:
        self.assertEqual(self.client.get(self.url, {"q": "dior", "scope": "all"}).status_code, 400)
        self.assertEqual(self.client.get(self.url, {"q": "dior", "scope": ""}).status_code, 400)

    def test_scoped_search_never_leaks_other_users(self) -> None:
        _pick(user=self.other, run=self.other_run, name="Secret Pick", house="Hidden")
        Fragrance.objects.create(user=self.other, name="Secret Own", house="Hidden", status="own")
        for scope in ("recommendations", "collection"):
            response = self.client.get(self.url, {"q": "hidden", "scope": scope})
            self.assertEqual(response.data["recommendations"], [])
            self.assertEqual(response.data["collection"], [])

    def test_partial_and_multi_token_matching(self) -> None:
        for name, house in [
            ("Oud Wood", "Tom Ford"),
            ("Ombré Leather", "Tom Ford"),
            ("Sauvage", "Dior"),
            ("L'Homme Idéal", "Guerlain"),
        ]:
            Fragrance.objects.create(user=self.user, name=name, house=house, status="own")
        cases = {
            "tom f": ["Ombré Leather", "Oud Wood"],
            "ford": ["Ombré Leather", "Oud Wood"],
            "oud": ["Oud Wood"],
            "ud wo": ["Oud Wood"],  # tokens match independently
            "sauv": ["Sauvage"],
            "ior": ["Sauvage"],
            "ideal": ["L'Homme Idéal"],
            "lhomme": ["L'Homme Idéal"],
            "l'homme ideal": ["L'Homme Idéal"],
            "ombre": ["Ombré Leather"],
            "guer": ["L'Homme Idéal"],
        }
        for q, expected in cases.items():
            response = self.client.get(self.url, {"q": q, "scope": "collection"})
            self.assertEqual(self.names(response=response, key="collection"), expected, q)

    def test_other_users_data_never_appears(self) -> None:
        _pick(user=self.other, run=self.other_run, name="Secret Pick", house="Hidden")
        Fragrance.objects.create(user=self.other, name="Secret Own", house="Hidden", status="own")
        for q in ("secret", "hidden"):
            response = self.client.get(self.url, {"q": q})
            self.assertEqual(response.data["recommendations"], [])
            self.assertEqual(response.data["collection"], [])

    def test_scoped_throttle(self) -> None:
        from unittest.mock import patch

        from fragrance.views import FailOpenScopedRateThrottle

        with patch.object(
            FailOpenScopedRateThrottle, "THROTTLE_RATES", {"search": "2/min"}
        ):
            codes = [self.client.get(self.url, {"q": "dior"}).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])


class QueryShapeAndThrottleTests(BrowseTestBase):
    def _seed(self, *, count: int) -> None:
        for index in range(count):
            run = RecommendationRun.objects.create(
                user=self.user, status="done", email_html="<p>" + "x" * 5000 + "</p>"
            )
            _pick(user=self.user, run=run, name=f"Pick {index}", house="Dior")

    def _capture(self, *, url: str, params: dict[str, str]) -> list[str]:
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200)
        return [query["sql"] for query in queries.captured_queries]

    def test_list_query_count_is_constant_and_skips_email_html(self) -> None:
        counts = []
        for size in (1, 10):
            Recommendation.objects.filter(user=self.user).delete()
            RecommendationRun.objects.filter(user=self.user).delete()
            self._seed(count=size)
            sql = self._capture(url="/api/v1/recommendations/", params={})
            counts.append(len(sql))
            self.assertFalse(any("email_html" in statement for statement in sql))
        self.assertEqual(counts, [1, 1])

    def test_search_query_count_is_constant_and_skips_email_html(self) -> None:
        self._seed(count=10)
        sql = self._capture(url="/api/v1/search/", params={"q": "pick"})
        self.assertEqual(len(sql), 2)
        self.assertFalse(any("email_html" in statement for statement in sql))

    def test_scoped_search_runs_one_query_and_skips_email_html(self) -> None:
        self._seed(count=10)
        sql = self._capture(
            url="/api/v1/search/", params={"q": "pick", "scope": "recommendations"}
        )
        self.assertEqual(len(sql), 1)
        self.assertFalse(any("email_html" in statement for statement in sql))

    def test_runs_query_count_is_constant_with_picks(self) -> None:
        counts = []
        for size in (1, 10):
            Recommendation.objects.filter(user=self.user).delete()
            RecommendationRun.objects.filter(user=self.user).delete()
            self._seed(count=size)
            counts.append(len(self._capture(url="/api/v1/runs/", params={})))
        self.assertEqual(counts, [2, 2])

    def test_search_fails_open_when_throttle_cache_is_down(self) -> None:
        from unittest.mock import patch

        import redis

        from fragrance.views import FailOpenScopedRateThrottle

        with patch.object(
            FailOpenScopedRateThrottle.cache,
            "get",
            side_effect=redis.exceptions.ConnectionError("down"),
        ):
            response = self.client.get("/api/v1/search/", {"q": "dior"})
        self.assertEqual(response.status_code, 200)

    def test_search_rate_is_120_per_minute(self) -> None:
        from django.conf import settings

        self.assertEqual(
            settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["search"], "120/min"
        )

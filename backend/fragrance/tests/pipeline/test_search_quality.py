"""Discovery query construction and per-search diagnostics logging."""

from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from fragrance.models import PreferenceProfile
from fragrance.search import (
    RETRY_QUERY_SUFFIXES,
    discovery_queries,
    run_discovery_searches,
    sanitize_query,
    searxng_search,
)


def _profile(*, one: str = "niche oud", two: str = "amber 2026") -> PreferenceProfile:
    return PreferenceProfile(search_angle_1=one, search_angle_2=two)


class DiscoveryQueryTests(SimpleTestCase):
    def test_attempt_one_is_the_two_angles_unchanged_plus_a_site_query(self) -> None:
        queries = discovery_queries(profile=_profile(), attempt=1)
        self.assertEqual(queries[:2], ["niche oud", "amber 2026"])
        self.assertEqual(
            queries[2],
            "niche oud site:fragrantica.com OR site:basenotes.net OR site:parfumo.com",
        )

    def test_site_tokens_survive_sanitising(self) -> None:
        query = discovery_queries(profile=_profile(), attempt=1)[2]
        self.assertEqual(sanitize_query(query=query), query)

    def test_command_words_are_still_stripped(self) -> None:
        self.assertEqual(sanitize_query(query="oud !!g :fr <3 site:basenotes.net"), "oud site:basenotes.net")

    def test_a_model_supplied_site_operator_cannot_redirect_the_source_query(self) -> None:
        queries = discovery_queries(profile=_profile(one="oud site:evil.example"), attempt=1)
        self.assertNotIn("evil.example", queries[2])
        self.assertIn("site:fragrantica.com", queries[2])

    def test_a_long_angle_cannot_push_the_site_filter_out_of_the_query(self) -> None:
        query = discovery_queries(profile=_profile(one="oud " * 300), attempt=1)[2]
        self.assertIn("site:parfumo.com", sanitize_query(query=query))

    def test_retry_attempts_reword_deterministically(self) -> None:
        second = discovery_queries(profile=_profile(), attempt=2)
        self.assertEqual(second, discovery_queries(profile=_profile(), attempt=2))
        self.assertEqual(second[0], f"niche oud {RETRY_QUERY_SUFFIXES[0]}")
        third = discovery_queries(profile=_profile(), attempt=3)
        self.assertEqual(third[1], f"amber 2026 {RETRY_QUERY_SUFFIXES[1]}")
        self.assertNotEqual(second, third)
        # The suffixes cycle rather than running off the end.
        wrapped = discovery_queries(profile=_profile(), attempt=2 + len(RETRY_QUERY_SUFFIXES))
        self.assertEqual(wrapped[0], second[0])

    def test_the_site_query_alternates_angle_by_attempt(self) -> None:
        self.assertTrue(discovery_queries(profile=_profile(), attempt=1)[2].startswith("niche oud"))
        self.assertTrue(discovery_queries(profile=_profile(), attempt=2)[2].startswith("amber 2026"))

    def test_a_blank_angle_adds_no_empty_query(self) -> None:
        self.assertEqual(discovery_queries(profile=_profile(one="", two=""), attempt=1), [])


class RunDiscoverySearchesTests(TestCase):
    def setUp(self) -> None:
        self.user = User.objects.create_user(username="dave", password="x")
        self.other = User.objects.create_user(username="frank", password="x")
        self.profile = PreferenceProfile.objects.create(
            user=self.user, loved_notes="a", liked_notes="b", disliked_notes="c",
            search_angle_1="niche oud", search_angle_2="amber 2026",
        )

    def test_three_queries_fire_and_results_are_deduplicated_by_url(self) -> None:
        def fake(query: str, num_results: int = 5, pageno: int = 1) -> list[dict]:
            return [
                {"title": "Shared", "url": "https://x.example/shared", "content": "c"},
                {"title": f"Own {len(query)}", "url": f"https://x.example/{len(query)}", "content": "c"},
            ]

        with patch("fragrance.search.searxng_search", side_effect=fake) as search:
            results = run_discovery_searches(user_id=self.user.id, profile_id=self.profile.id)

        self.assertEqual(search.call_count, 3)
        urls = [r["url"] for r in results]
        self.assertEqual(len(urls), len(set(urls)))
        self.assertEqual(urls.count("https://x.example/shared"), 1)
        self.assertEqual(len(results), 4)

    def test_results_stay_bounded(self) -> None:
        huge = {"title": "T" * 1000, "url": "https://x.example/1", "content": "C" * 5000}
        with patch("fragrance.search.searxng_search", return_value=[huge]):
            results = run_discovery_searches(user_id=self.user.id, profile_id=self.profile.id)
        self.assertEqual(len(results), 1)
        self.assertLessEqual(len(results[0]["title"]), 200)
        self.assertLessEqual(len(results[0]["content"]), 600)

    def test_another_users_profile_is_not_readable(self) -> None:
        with self.assertRaises(PreferenceProfile.DoesNotExist):
            run_discovery_searches(user_id=self.other.id, profile_id=self.profile.id)

    def test_a_retry_changes_the_queries_and_the_page(self) -> None:
        with patch("fragrance.search.searxng_search", return_value=[]) as search:
            run_discovery_searches(user_id=self.user.id, profile_id=self.profile.id, attempt=1)
            first = [(c.kwargs["query"], c.kwargs["pageno"]) for c in search.call_args_list]
            search.reset_mock()
            run_discovery_searches(user_id=self.user.id, profile_id=self.profile.id, attempt=2)
            second = [(c.kwargs["query"], c.kwargs["pageno"]) for c in search.call_args_list]
        self.assertEqual(first[0], ("niche oud", 1))
        self.assertNotEqual([q for q, _ in first], [q for q, _ in second])
        self.assertTrue(all(page == 2 for _, page in second))


def _response(*, payload: dict, status: int = 200) -> MagicMock:
    response = MagicMock(spec=requests.Response)
    response.status_code = status
    response.ok = status < 400
    response.json.return_value = payload
    response.raise_for_status.side_effect = (
        requests.HTTPError(f"{status}") if status >= 400 else None
    )
    return response


class SearchDiagnosticsTests(SimpleTestCase):
    SECRET_QUERY = "my private taste oud"

    def _search(self, *, payload: dict, status: int = 200):
        with (
            patch("fragrance.search.requests.get", return_value=_response(payload=payload, status=status)),
            self.assertLogs("fragrance.search", level="INFO") as logs,
        ):
            try:
                results = searxng_search(query=self.SECRET_QUERY)
            except requests.HTTPError:
                results = None
        return results, logs

    def _payload(self, *engine_sets: list[str]) -> dict:
        return {
            "results": [
                {"title": f"T{i}", "url": f"https://secret.example/{i}", "content": "c", "engines": engines}
                for i, engines in enumerate(engine_sets)
            ],
            "unresponsive_engines": [["google", "CAPTCHA"], ["bing", "timeout"]],
        }

    def test_logs_counts_engines_unresponsive_status_and_elapsed(self) -> None:
        _, logs = self._search(payload=self._payload(["brave"], ["brave", "duckduckgo"], ["duckduckgo"]))

        self.assertEqual(len(logs.records), 1)
        record = logs.records[0]
        self.assertEqual(record.levelname, "INFO")
        message = record.getMessage()
        self.assertIn("status=200", message)
        self.assertIn("results=3", message)
        self.assertIn("'brave': 2", message)
        self.assertIn("'duckduckgo': 2", message)
        self.assertIn("bing:timeout", message)
        self.assertIn("google:CAPTCHA", message)
        self.assertRegex(message, r"elapsed_ms=\d+")

    def test_never_logs_query_text_or_result_urls_and_titles(self) -> None:
        _, logs = self._search(payload=self._payload(["brave"], ["brave", "x"]))
        text = "\n".join(r.getMessage() for r in logs.records)
        self.assertNotIn("private", text)
        self.assertNotIn("oud", text)
        self.assertNotIn("secret.example", text)
        self.assertNotIn("T0", text)

    def test_zero_results_warn(self) -> None:
        _, logs = self._search(payload={"results": [], "unresponsive_engines": []})
        self.assertEqual(logs.records[0].levelname, "WARNING")

    def test_a_single_answering_engine_warns(self) -> None:
        _, logs = self._search(payload=self._payload(["brave"], ["brave"]))
        self.assertEqual(logs.records[0].levelname, "WARNING")

    def test_two_engines_do_not_warn(self) -> None:
        _, logs = self._search(payload=self._payload(["brave"], ["duckduckgo"]))
        self.assertEqual(logs.records[0].levelname, "INFO")

    def test_results_are_still_returned_trimmed_to_num_results(self) -> None:
        results, _ = self._search(payload=self._payload(*[["brave", "ddg"]] * 8))
        self.assertEqual(len(results), 5)

    def test_missing_engine_fields_are_tolerated(self) -> None:
        results, logs = self._search(payload={"results": [{"title": "t", "url": "u"}]})
        self.assertEqual(len(results), 1)
        self.assertEqual(logs.records[0].levelname, "WARNING")

    def test_an_http_error_is_logged_without_the_query_and_still_raises(self) -> None:
        results, logs = self._search(payload={}, status=502)
        self.assertIsNone(results)
        message = logs.records[0].getMessage()
        self.assertIn("status=502", message)
        self.assertNotIn("oud", message)

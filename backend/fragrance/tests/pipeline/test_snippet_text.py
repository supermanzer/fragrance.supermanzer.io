"""Search titles and snippets are plain text: no tags, no entities."""

from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from fragrance.evaluation import gather_description
from fragrance.plaintext import plain_text
from fragrance.search import searxng_search


class PlainTextTests(SimpleTestCase):
    def test_markup_and_entities(self) -> None:
        for raw, expected in (
            ("<strong>Title</strong> here", "Title here"),
            ('<div class="a"><b><i>Oud</i></b> Wood</div>', " Oud Wood "),
            ("Dior<br/>Sauvage", "Dior Sauvage"),
            ("Sau<em>vage</em>", "Sauvage"),
            ("Dolce &amp; Gabbana", "Dolce & Gabbana"),
            ("Penhaligon&#39;s", "Penhaligon's"),
            ("&lt;strong&gt;Title&lt;/strong&gt;", "Title"),
            ("a<!-- note -->b", "ab"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(plain_text(value=raw), expected)

    def test_plain_text_is_unchanged(self) -> None:
        text = "Rated 4.5/5: a < b, <3 it, R&D > marketing"
        self.assertEqual(plain_text(value=text), text)

    def test_non_text_is_empty(self) -> None:
        self.assertEqual(plain_text(value=None), "")


class SnippetBoundaryTests(SimpleTestCase):
    def test_search_results_are_cleaned(self) -> None:
        response = MagicMock(ok=True, status_code=200)
        response.json.return_value = {
            "results": [
                {
                    "title": "<strong>Sauvage</strong> &amp; more",
                    "url": "https://example.com/?a=1&amp=2",
                    "content": "Dior&#39;s <b>Sauvage</b>",
                },
                {"title": "t", "url": "u", "content": None},
            ]
        }
        with patch("fragrance.search.requests.get", return_value=response):
            first, second = searxng_search(query="sauvage")

        self.assertEqual(
            first,
            {
                "title": "Sauvage & more",
                "url": "https://example.com/?a=1&amp=2",
                "content": "Dior's Sauvage",
            },
        )
        self.assertEqual(second["content"], "")

    def test_a_snippet_stored_with_markup_is_cleaned_before_the_model_sees_it(self) -> None:
        with patch("fragrance.evaluation.searxng_search", return_value=[]):
            description = gather_description(
                name="Sauvage", house="Dior", snippet="<strong>Sauvage</strong> &amp; amber"
            )
        self.assertEqual(description, "Sauvage & amber")

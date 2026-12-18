import unittest
from unittest.mock import Mock, call

from infrastructure.competitor_site_fetching import fetch_competitor_pages


class CompetitorTests(unittest.TestCase):
    def test_one_fetch_per_url_per_call_including_failures(self):
        competitors = [
            {"id": "c1", "url": "https://Foo.Example:443#contacts"},
            {"id": "c2", "url": None},
            {"id": "c3", "url": "https://foo.example/"},
            {"id": "c4", "url": "https://127.0.0.1"},
        ]
        error = {
            "url": "https://foo.example/",
            "status": "error",
            "text": None,
            "error_code": "timeout",
        }
        fetch = Mock(return_value=error)
        for _ in range(2):
            pages = fetch_competitor_pages(competitors, fetch)
            self.assertEqual(
                [page["competitor_id"] for page in pages], ["c1", "c3", "c4"]
            )
            self.assertEqual(
                [page["error_code"] for page in pages],
                ["timeout", "timeout", "invalid_url"],
            )
        self.assertNotIn("competitor_id", error)
        self.assertEqual(fetch.call_args_list, [call("https://foo.example/")] * 2)

    def test_does_not_swallow_stop_signal_or_fetch_missing_sites(self):
        fetch = Mock(side_effect=RuntimeError("paused"))
        self.assertEqual(fetch_competitor_pages([{"id": "c1", "url": None}], fetch), [])
        fetch.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "paused"):
            fetch_competitor_pages([{"id": "c1", "url": "https://site.example"}], fetch)

    def test_checkpoints_each_page_before_next_dispatch(self):
        rivals = [
            {"id": name, "url": url}
            for name, url in [
                ("c1", "https://site.example/"),
                ("c2", "https://site.example/#info"),
                ("c3", "http://insecure.example/"),
                ("c4", "https://other.example/"),
            ]
        ]
        fetch = Mock(
            side_effect=[
                {"url": "https://site.example/", "status": "ok", "text": "Test"},
                RuntimeError("exhausted"),
            ]
        )
        saved = []
        with self.assertRaisesRegex(RuntimeError, "exhausted"):
            fetch_competitor_pages(rivals, fetch, on_page=saved.append)
        self.assertEqual([row["competitor_id"] for row in saved], ["c1", "c2", "c3"])
        self.assertEqual(saved[2]["status"], "error")

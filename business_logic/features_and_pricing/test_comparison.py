import unittest
from unittest.mock import Mock

from business_logic.features_and_pricing import comparison

PLAN = {
    "offer": {"product": "Meeting room", "market": "Vienna"},
    "jobs": [{"criteria": ["8 seats"]}, {"criteria": ["8 seats", "Hourly booking"]}],
}
RIVAL = {"id": "c1", "name": "Forum", "url": "https://forum.example/delphi"}
TARIFF = "https://forum.example/prices"
PAGE = {
    "competitor_id": "c1",
    "url": RIVAL["url"],
    "status": "ok",
    "text": "Raum Delphi für bis 8 Personen. Raum Venus für 12 Personen.",
    "related_pages": [
        {"url": "https://forum.example/faq", "status": "error", "text": None},
        {
            "url": TARIFF,
            "status": "ok",
            "text": "Delphi ab 30 € pro Stunde. Mindestbuchung 2 Stunden. Vorkasse.",
        },
    ],
}
FEATURE = {
    "field": "features",
    "page_index": 0,
    "value": "bis 8 Personen",
    "quote": "Raum Delphi für bis 8 Personen.",
}
PRICE = {
    "field": "price",
    "page_index": 1,
    "value": "ab 30 € pro Stunde",
    "quote": "Delphi ab 30 € pro Stunde.",
}


class ComparisonTest(unittest.TestCase):
    def test_build_comparison_and_provenance(self):
        terms = [
            {"field": "terms", "page_index": 1, "value": value, "quote": value + "."}
            for value in ("Mindestbuchung 2 Stunden", "Vorkasse")
        ]
        generate = Mock(return_value={"items": [FEATURE, FEATURE, PRICE, *terms]})
        (row,) = comparison(PLAN, [RIVAL], [PAGE], generate)
        generate.assert_called_once()
        task, payload = generate.call_args.args
        self.assertNotIn(TARIFF, task)
        self.assertEqual(payload["criteria"], ["8 seats", "Hourly booking"])
        self.assertEqual([p["url"] for p in payload["pages"]], [RIVAL["url"], TARIFF])
        self.assertEqual(row["competitor_id"], "c1")
        self.assertEqual(row["features"], ["bis 8 Personen"])
        self.assertEqual(row["price"], PRICE["value"])
        self.assertEqual(row["terms"], "Mindestbuchung 2 Stunden\nVorkasse")
        self.assertEqual(len(row["evidence"]), 4)
        for item, fact in zip([FEATURE, PRICE, *terms], row["evidence"]):
            source = payload["pages"][item["page_index"]]
            self.assertEqual(fact["url"], source["url"])
            self.assertEqual(fact["field"], item["field"])
            self.assertEqual(fact["value"], item["value"])
            self.assertEqual(fact["quote"], item["quote"])

    def test_missing_data_is_unknown(self):
        rivals = [
            {**RIVAL, "id": "c0", "url": None},
            RIVAL,
            {**RIVAL, "id": "c2"},
            {**RIVAL, "id": "c3"},
        ]
        pages = [
            {**PAGE, "competitor_id": "c2", "text": "  "},
            {**PAGE, "status": "error", "text": None},
        ]
        generate = Mock()
        self.assertEqual(comparison(PLAN, [], [], generate), [])
        rows = comparison(PLAN, rivals, pages, generate)
        generate.assert_not_called()
        self.assertEqual([r["competitor_id"] for r in rows], ["c0", "c1", "c2", "c3"])
        for row in rows:
            self.assertEqual(row["evidence"], [])
            for field in ("features", "price", "terms"):
                self.assertIsNone(row[field])

    def test_exact_source_after_redirect(self):
        url = "https://forum.example/rooms/delphi"
        generate = Mock(return_value={"items": [FEATURE]})
        (row,) = comparison(PLAN, [RIVAL], [{**PAGE, "final_url": url}], generate)
        self.assertEqual(row["evidence"][0]["url"], url)
        self.assertEqual(generate.call_args.args[1]["pages"][0]["url"], url)

    def test_isolate_competitor_context(self):
        other = {"id": "c2", "name": "Hall", "url": "https://hall.example"}
        page = {
            "competitor_id": "c2",
            "url": other["url"],
            "status": "ok",
            "text": "Hall",
        }
        generate = Mock(side_effect=[{"items": []}, {"items": [FEATURE]}])
        rows = comparison(PLAN, [other, RIVAL], [PAGE, page], generate)
        self.assertEqual(generate.call_count, 2)
        self.assertEqual(
            generate.call_args_list[0].args[1]["pages"],
            [{"url": other["url"], "text": "Hall"}],
        )
        self.assertIsNone(rows[0]["features"])
        self.assertEqual(rows[1]["features"], ["bis 8 Personen"])

    def test_reject_wrong_sources_before_generation(self):
        generate = Mock()
        for page in (
            {**PAGE, "url": TARIFF},
            {**PAGE, "final_url": "https://other.example/"},
            {**PAGE, "related_pages": [{**PAGE, "url": "https://other.example/"}]},
            {**PAGE, "related_pages": [{**PAGE, "url": "http://forum.example/"}]},
            {**PAGE, "text": "€" * 60_000},
        ):
            with self.subTest(url=page["url"]), self.assertRaises(ValueError):
                comparison(PLAN, [RIVAL], [page], generate)
        generate.assert_not_called()

    def test_reject_unsupported_data_without_retry(self):
        for change in (
            {"field": "ranking"},
            {"page_index": True},
            {"page_index": -1},
            {"page_index": 0},
            {"page_index": 2},
            {"url": TARIFF},
            {"quote": "Delphi ab 30 € pro Tag."},
            {"value": "Mindestbuchung"},
            {"value": ""},
            {"quote": None},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                generate = Mock(return_value={"items": [{**PRICE, **change}]})
                comparison(PLAN, [RIVAL], [PAGE], generate)
            generate.assert_called_once()

    def test_reject_clipped_number_in_value_or_quote(self):
        page = {**PAGE, "text": "Raum Delphi für 18 Personen."}
        for quote in (page["text"], "8 Personen"):
            item = {**FEATURE, "quote": quote, "value": "8 Personen"}
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                comparison(PLAN, [RIVAL], [page], Mock(return_value={"items": [item]}))

    def test_reject_conflicting_prices(self):
        page = {**PAGE, "text": "Delphi kostet 45 € pro Stunde."}
        price = {
            **PRICE,
            "page_index": 0,
            "value": "45 € pro Stunde",
            "quote": page["text"],
        }
        with self.assertRaisesRegex(ValueError, "invalid_comparison_summary"):
            comparison(
                PLAN, [RIVAL], [page], Mock(return_value={"items": [PRICE, price]})
            )

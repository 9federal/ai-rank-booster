"""Reproduce clipped facts and misleading quote fragments without a model call."""

import unittest
from copy import deepcopy

from business_logic.report_content import assemble

from .evidence_guard import check_report_candidates
from .team import _review_report


def edit(quote, index=None, action="Check the published deadline."):
    return {
        "action": action,
        "evidence": [{"answer_id": "a1", "quote": quote, "fact_index": index}],
    }


class EvidenceGuardTest(unittest.TestCase):
    def setUp(self):
        self.payload = {
            "client": {"brand": "Studio", "url": "https://studio.example/"},
            "aliases": ["Atelier"],
            "questions": [{"id": "q1", "job_id": "j1"}],
            "jobs": [{"id": "j1"}],
            "coverage": {"ok": 1, "planned": 1, "error": 0, "no_overview": 0},
            "answers": [
                {"id": "a1", "question_id": "q1", "text": "Other", "sources": []}
            ],
            "competitors": [
                {
                    "id": "c1",
                    "name": "Other",
                    "url": "https://other.example/",
                    "answer_ids": ["a1"],
                }
            ],
            "pages": {"c1": "Free"},
        }
        self.raw = {
            "comparison": {"c1": []},
            "classifications": {"a1": {"first": "c1", "also_recommended": []}},
            "actions": [],
        }

    def check(self):
        original = deepcopy((self.payload, self.raw))
        checked = check_report_candidates(self.payload, self.raw)
        self.assertEqual((self.payload, self.raw), original)
        self.assertIsNot(checked, self.raw)
        try:
            return assemble(self.payload, checked)
        except ValueError:
            return _review_report(self.payload, checked)

    def test_clipped_facts_fail_even_if_the_quote_is_also_clipped(self):
        for field, page, value in (
            ("price", "€19.99", "€19"),
            ("price", "€19,99", "€19"),
            ("price", "€19.99 per hour", "€19.99"),
            ("price", "€19.99/month", "€19.99"),
            ("price", "$19 a night", "$19"),
            ("price", "€19 per hour plus VAT", "€19 per hour"),
            ("price", "From €19", "€19"),
            ("price", "ab 19 € pro Stunde", "19 € pro Stunde"),
            ("price", "19 EUR", "19"),
            ("terms", "Cancellation is not free.", "free"),
            ("features", "No parking available.", "parking available"),
            ("features", "Parking is not available.", "Parking"),
            ("terms", "Stornierung nicht kostenlos.", "kostenlos"),
            ("terms", "Отмена не бесплатная.", "бесплатная"),
        ):
            for quote in (page, value):
                with self.subTest(page=page, quote=quote):
                    self.payload["pages"]["c1"] = page
                    self.raw["comparison"]["c1"] = [
                        {"field": field, "value": value, "quote": quote}
                    ]
                    self.assertEqual(self.check()["comparison"][0]["evidence"], [])

    def test_qualified_values_survive(self):
        for field, value in (
            ("price", "from €19.99 per hour plus VAT"),
            ("price", "ab 19 € pro Stunde"),
            ("price", "€30 per session"),
            ("price", "Free"),
            ("terms", "not free"),
            ("features", "No parking available"),
        ):
            with self.subTest(value=value):
                page = self.payload["pages"]["c1"] = f"Other. {value}. Book now."
                self.raw["comparison"]["c1"] = [
                    {"field": field, "value": value, "quote": f"{value}."}
                ]
                result = self.check()["comparison"][0]["evidence"]
                self.assertEqual(result[0]["value"], value, page)

    def test_brand_must_be_visible_in_original_answer(self):
        for text, quote in (
            ("PhotoStudio offers €3 tickets.", "Studio offers €3 tickets."),
            ("See https://studio.example/offers", "studio.example/offers"),
            ("See studio.example/offers", "See studio.example/offers"),
            ("See https://example.com/Studio/offers", "Studio/offers"),
            ("I do not recommend Studio.", "recommend Studio."),
            ("Studio.", "Studio."),
        ):
            with self.subTest(text=text):
                self.payload["answers"][0]["text"] = text
                self.raw["actions"] = [edit(quote)]
                self.assertEqual(self.check()["actions"], [])

    def test_supported_alias_and_markdown_survive_once(self):
        quote = "[Atelier](https://studio.example/) omits the deadline."
        self.payload["answers"][0]["text"] = quote
        self.raw["actions"] = [edit(quote)] * 2 + [
            edit(quote, action="CHECK  the published deadline!")
        ]
        result = self.check()
        self.assertEqual(len(result["actions"]), 1)
        self.assertIn(quote, result["actions"][0]["observation"])

    def test_rejected_fact_cannot_shift_evidence_to_the_next_slot(self):
        self.payload["pages"]["c1"] = "€19.99 monthly. Book in advance."
        self.raw["comparison"]["c1"] = [
            {"field": "price", "value": "€19", "quote": "€19.99 monthly."},
            {"field": "terms", "value": "Book in advance", "quote": "Book in advance."},
        ]
        self.raw["actions"] = [
            edit("Other", 0, "Compare prices."),
            edit("Other", 1, "Check the booking deadline."),
        ]
        result = self.check()
        self.assertIsNone(result["comparison"][0]["price"])
        self.assertEqual(
            [a["action"] for a in result["actions"]], ["Check the booking deadline."]
        )
        self.assertIn("Book in advance.", result["actions"][0]["observation"])
        self.assertEqual(result["report_evidence"]["Other"]["first"], ["a1"])

    def test_bad_evidence_does_not_hide_a_supported_duplicate(self):
        self.payload["answers"][0]["text"] = "Studio omits the deadline."
        self.raw["actions"] = [edit("Studio"), edit("Studio omits the deadline.")]
        result = self.check()
        self.assertEqual(len(result["actions"]), 1)
        self.assertIn("omits the deadline.", result["actions"][0]["observation"])

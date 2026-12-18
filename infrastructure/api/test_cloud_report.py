"""Verify that the model can classify evidence but never supply its own counts."""

import unittest
from copy import deepcopy

from business_logic.report_content import assemble, report_input, schema

from .contracts import validate_report


class CloudReportTest(unittest.TestCase):
    def setUp(self):
        self.plan = {
            "offer": {"brand": "Studio", "url": "https://studio.example/"},
            "company": {"aliases": ["Atelier"]},
            "questions": [{"id": "q1", "job_id": "j1", "text": "Which?"}],
            "jobs": [
                {
                    "id": "j1",
                    "situation": "Shopping",
                    "goal": "Choose",
                    "criteria": ["Cost"],
                }
            ],
        }
        self.answers = [
            {
                "id": "a1",
                "status": "ok",
                "question_id": "q1",
                "text": "Atelier and Other",
                "sources": [
                    {"url": "https://www.studio.example/p"},
                    {"url": "https://studio.example/q"},
                ],
            },
            {
                "id": "a2",
                "status": "ok",
                "question_id": "q1",
                "text": "Other, Third https://studio.example/",
                "sources": [{"url": "https://other.example/x"}],
            },
            {"id": "a3", "status": "no_overview"},
        ]
        self.rivals = [
            {
                "id": "c1",
                "name": "Other",
                "answer_ids": ["a1", "a2"],
                "url": "https://other.example/",
            },
            {"id": "c2", "name": "Third", "answer_ids": ["a2"], "url": None},
        ]
        self.pages = [
            {
                "status": "ok",
                "competitor_id": "c1",
                "url": "https://other.example/",
                "text": "Free",
            }
        ]
        self.data = report_input(self.plan, self.answers, self.rivals, self.pages)
        self.raw = {
            "classifications": {
                "a1": {"first": "client", "also_recommended": ["c1", "c1"]},
                "a2": {"first": "c1", "also_recommended": []},
            },
            "comparison": {
                "c1": [{"field": "price", "value": "Free", "quote": "Free"}]
            },
            "actions": [
                {
                    "evidence": [
                        {"answer_id": "a2", "quote": "Other, Third", "fact_index": 0}
                    ],
                    "action": "Clarify price",
                }
            ],
        }

    def test_evidence_by_exact_brand_supplies_each_count_once(self):
        result = assemble(self.data, self.raw)
        evidence = result["report_evidence"]
        self.assertEqual(set(evidence), {"Studio", "Other", "Third"})
        self.assertEqual(evidence["Studio"]["cited"], ["a1"])
        self.assertEqual(evidence["Third"]["cited"], [])
        self.assertEqual(
            evidence["Other"],
            {
                "mentioned": ["a1", "a2"],
                "recommended": ["a1", "a2"],
                "first": ["a2"],
                "cited": ["a2"],
            },
        )
        for metric in result["metrics"]:
            for field, ids in evidence[metric["brand"]].items():
                self.assertEqual(len(ids), metric[field] or 0)
                self.assertEqual(len(ids), len(set(ids)))

    def test_builds_valid_metrics_for_all_brands_without_model_counts(self):
        result = assemble(self.data, self.raw)
        audit = {
            "plan": self.plan,
            "competitors": self.rivals,
            "answers": self.answers,
            "pages": self.pages,
            "attempts": [{}] * 3,
        }
        self.assertEqual(validate_report(result, audit), result)
        self.assertEqual(
            result["coverage"], {"planned": 3, "ok": 2, "no_overview": 1, "error": 0}
        )
        self.assertEqual(
            result["metrics"],
            [
                {
                    "brand": "Studio",
                    "mentioned": 1,
                    "recommended": 1,
                    "first": 1,
                    "cited": 1,
                },
                {
                    "brand": "Other",
                    "mentioned": 2,
                    "recommended": 2,
                    "first": 1,
                    "cited": 1,
                },
                {
                    "brand": "Third",
                    "mentioned": 1,
                    "recommended": 0,
                    "first": 0,
                    "cited": None,
                },
            ],
        )
        self.assertEqual(
            result["comparison"][1],
            {
                "competitor_id": "c2",
                "features": None,
                "terms": None,
                "price": None,
                "evidence": [],
            },
        )
        self.assertEqual(result["actions"][0]["answer_ids"], ["a2"])
        self.assertEqual(result["actions"][0]["target_url"], self.plan["offer"]["url"])

    def test_schema_binds_each_pick_and_action_to_available_evidence(self):
        props = schema(self.data)["properties"]
        rows = props["classifications"]["properties"]
        self.assertEqual(set(rows), {"a1", "a2"})
        self.assertEqual(rows["a2"]["properties"]["first"]["enum"], ["c1", "c2", None])
        self.assertEqual(set(props["comparison"]["properties"]), {"c1"})
        self.assertEqual(
            props["actions"]["items"]["properties"]["evidence"]["items"]["properties"][
                "answer_id"
            ]["enum"],
            ["a1", "a2"],
        )

    def test_rejects_made_up_picks_counts_or_references(self):
        for edit in (
            lambda x: x["classifications"].pop("a2"),
            lambda x: x["classifications"]["a2"].update(first="client"),
            lambda x: x["classifications"]["a1"].update(also_recommended=["c2"]),
            lambda x: x["comparison"].update(c2={}),
            lambda x: x["actions"][0]["evidence"][0].update(answer_id="a3"),
            lambda x: x["actions"][0]["evidence"][0].update(quote="Other is best"),
            lambda x: x["actions"][0]["evidence"][0].update(fact_index=12),
            lambda x: x["comparison"]["c1"][0].update(value="€5", quote="€5"),
            lambda x: x["actions"][0].update(target_url="https://else.example"),
            lambda x: x.update(metrics=[]),
        ):
            raw = deepcopy(self.raw)
            edit(raw)
            with self.assertRaises(ValueError):
                assemble(self.data, raw)

    def test_negative_mention_and_lookalike_source_are_not_recommendations_or_citations(
        self,
    ):
        self.data["answers"][0].update(
            text="I would avoid Studio. Other is cheaper.",
            sources=["https://studio.example.other.example/"],
        )
        self.raw["classifications"]["a1"] = {"first": "c1", "also_recommended": []}
        client = assemble(self.data, self.raw)["metrics"][0]
        self.assertEqual(
            client,
            {
                "brand": "Studio",
                "mentioned": 1,
                "recommended": 0,
                "first": 0,
                "cited": 0,
            },
        )

    def test_no_rivals_or_mentions_needs_no_guessed_winner(self):
        self.answers[0]["text"] = "Studios"
        data = report_input(self.plan, self.answers, [], [])
        self.raw.update(
            comparison={},
            actions=[],
            classifications={
                aid: {"first": None, "also_recommended": []} for aid in ("a1", "a2")
            },
        )
        self.assertEqual(assemble(data, self.raw)["metrics"][0]["mentioned"], 0)
        self.assertEqual(schema(data)["properties"]["comparison"]["properties"], {})

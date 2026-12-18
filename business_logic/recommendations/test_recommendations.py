import unittest
from unittest.mock import Mock

from business_logic.recommendations import actions

PLAN = {
    "offer": {
        "brand": "Kursraum",
        "url": "https://kursraum.example/workshop",
        "product": "AI workshop",
        "market": "Vienna",
        "audience": "Beginners",
        "features": ["Evening class"],
    },
    "jobs": [
        {
            "id": "j1",
            "situation": "After work",
            "goal": "Try AI",
            "criteria": ["After 6 pm"],
        },
        {"id": "j2", "situation": "On a budget", "goal": "Try AI", "criteria": ["€25"]},
    ],
    "questions": [
        {"id": "q1", "job_id": "j1", "text": "Which class starts after 6 pm?"},
        {"id": "q2", "job_id": "j2", "text": "Was kostet ein Kurs?"},
    ],
}
CLIENT = "Kursraum does not list a start time."
RIVAL = "I recommend Abendwerk because it starts at 7 pm."
ANSWERS = [
    {"id": "a1", "question_id": "q1", "status": "ok", "text": RIVAL + " " + CLIENT},
    {"id": "a2", "question_id": "q1", "status": "ok", "text": CLIENT},
    {"id": "a3", "question_id": "q2", "status": "ok", "text": "Kursraum kostet €25."},
    {"id": "a4", "question_id": "q1", "status": "error", "text": "Private error"},
    {"id": "a5", "question_id": "q1", "status": "no_overview", "text": None},
]
COMPETITORS = [
    {
        "id": "c1",
        "name": "Abendwerk",
        "url": "https://abendwerk.example/",
        "answer_ids": ["a1"],
    }
]
FACT = {
    "field": "features",
    "value": "7 pm",
    "url": "https://abendwerk.example/faq",
    "quote": "The workshop starts at 7 pm.",
}
ROW = {
    "competitor_id": "c1",
    "features": ["7 pm"],
    "terms": None,
    "price": None,
    "evidence": [FACT],
}
METRICS = [
    {"brand": "Kursraum", "mentioned": 3, "recommended": 0, "first": 0, "cited": 0},
    {"brand": "Abendwerk", "mentioned": 1, "recommended": 1, "first": 0, "cited": 1},
]
ACTION = "Verify the workshop start time and show it next to the booking button."
RIVAL_REF = {"answer_id": "a1", "quote": RIVAL, "fact_index": 0}
CLIENT_REF = {"answer_id": "a2", "quote": CLIENT, "fact_index": None}


def suggest(*refs):
    return {"items": [{"action": ACTION, "evidence": list(refs)}]}


class RecommendationsTest(unittest.TestCase):
    def test_links_original_answers_and_verified_site_fact(self):
        generate = Mock(return_value=suggest(RIVAL_REF, CLIENT_REF))
        [result] = actions(PLAN, ANSWERS, COMPETITORS, [ROW], METRICS, generate)
        generate.assert_called_once()
        task, payload = generate.call_args.args
        self.assertIn("fact_index", task)
        self.assertNotIn(RIVAL, task)
        self.assertEqual([a["id"] for a in payload["answers"]], ["a1", "a2", "a3"])
        self.assertEqual(payload["facts"][0]["quote"], FACT["quote"])
        self.assertEqual(payload["questions"][0]["job_id"], "j1")
        self.assertEqual(payload["metrics"], METRICS)
        self.assertEqual(result["target_url"], PLAN["offer"]["url"])
        self.assertEqual(result["action"], ACTION)
        self.assertEqual(result["answer_ids"], ["a1", "a2"])
        for fragment in (CLIENT, RIVAL, FACT["url"], FACT["quote"]):
            self.assertIn(fragment, result["observation"])

    def test_client_only_needs_no_competitor(self):
        generate = Mock(return_value=suggest(CLIENT_REF))
        [result] = actions(PLAN, ANSWERS[1:], [], [], METRICS[:1], generate)
        self.assertEqual(result["answer_ids"], ["a2"])
        self.assertNotIn("Abendwerk", result["observation"])

    def test_no_evidence_no_actions(self):
        generate = Mock(return_value={"items": []})
        self.assertEqual(actions(PLAN, ANSWERS[3:], [], [], [], generate), [])
        generate.assert_not_called()
        self.assertEqual(
            actions(PLAN, ANSWERS, COMPETITORS, [ROW], METRICS, generate), []
        )
        generate.assert_called_once()

    def test_unverified_or_conflicting_references_stop_the_call(self):
        for refs in (
            [],
            [CLIENT_REF, CLIENT_REF],
            [
                CLIENT_REF,
                {"answer_id": "a3", "quote": ANSWERS[2]["text"], "fact_index": None},
            ],
            [{**CLIENT_REF, "answer_id": "a4"}],
            [{**CLIENT_REF, "answer_id": "a5"}],
            [{**CLIENT_REF, "answer_id": "invented"}],
            [{**CLIENT_REF, "quote": "Invented Kursraum quote."}],
            [{**CLIENT_REF, "fact_index": 0}],
            [{**RIVAL_REF, "quote": CLIENT}],
            [{**RIVAL_REF, "fact_index": None}],
            [{**RIVAL_REF, "fact_index": -1}],
            [{**RIVAL_REF, "fact_index": False}],
            [{**RIVAL_REF, "fact_index": 1}],
        ):
            generate = Mock(return_value=suggest(*refs))
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                actions(PLAN, ANSWERS, COMPETITORS, [ROW], METRICS, generate)
            generate.assert_called_once()

    def test_no_unverified_display_fact_or_foreign_site(self):
        for fact in (
            {**FACT, "value": "workshop"},
            {**FACT, "url": "https://other.example/"},
            {**FACT, "url": "https://viewer@abendwerk.example/"},
            {**FACT, "url": "https://abendwerk.example:8443/"},
            {**FACT, "quote": "Invented workshop time"},
        ):
            generate = Mock()
            with self.subTest(fact=fact), self.assertRaises(ValueError):
                actions(
                    PLAN,
                    ANSWERS,
                    COMPETITORS,
                    [{**ROW, "evidence": [fact]}],
                    METRICS,
                    generate,
                )
            generate.assert_not_called()

    def test_strip_source_parameters_from_observations(self):
        fact = {**FACT, "url": FACT["url"] + "?ref=private#hidden"}
        generate = Mock(return_value=suggest(RIVAL_REF))
        [result] = actions(
            PLAN, ANSWERS, COMPETITORS, [{**ROW, "evidence": [fact]}], METRICS, generate
        )
        self.assertIn(FACT["url"], result["observation"])
        self.assertNotIn("private", result["observation"])
        self.assertNotIn("hidden", result["observation"])

    def test_no_model_supplied_destination_or_extra_fields(self):
        for result in (
            None,
            {},
            {"items": [None]},
            {
                "items": [
                    {
                        "action": ACTION,
                        "target_url": "https://other.example/",
                        "evidence": [CLIENT_REF],
                    }
                ]
            },
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                actions(
                    PLAN,
                    ANSWERS,
                    COMPETITORS,
                    [ROW],
                    METRICS,
                    Mock(return_value=result),
                )

    def test_reject_oversized_input_and_broken_question_links_before_call(self):
        for answers in (
            [{**ANSWERS[0], "text": "ё" * 80000}],
            [{**ANSWERS[0], "question_id": "invented"}],
            [ANSWERS[0], ANSWERS[0]],
        ):
            generate = Mock()
            with self.assertRaises(ValueError):
                actions(PLAN, answers, COMPETITORS, [ROW], METRICS, generate)
            generate.assert_not_called()

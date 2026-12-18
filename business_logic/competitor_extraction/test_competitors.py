import unittest
from unittest.mock import Mock

from business_logic import competitors

OFFER = {
    "brand": "Kursraum",
    "aliases": ["KR"],
    "url": "https://www.kursraum.example/workshop",
    "product": "AI workshop",
    "market": "Vienna",
}
RIVAL = "https://abendwerk.example/workshop"
ANSWERS = [
    {
        "id": "a1",
        "status": "ok",
        "text": "Try [Abendwerk](https://abendwerk.example/workshop) or Nova.",
        "sources": [{"url": RIVAL, "title": "Abendwerk"}],
    },
    {
        "id": "a2",
        "status": "ok",
        "text": "Avoid ABENDWERK (AW). Choose Kursraum (KR).",
        "sources": [{"url": "https://book.kursraum.example/", "title": "KR"}],
    },
    {"id": "a3", "status": "error", "text": "Nova"},
    {"id": "a4", "status": "no_overview", "text": None},
]


def mention(aid="a1", name="Abendwerk", label=None, index=None):
    return {
        "answer_id": aid,
        "name": name,
        "label": label or name,
        "source_index": index,
    }


class ExtractionTest(unittest.TestCase):
    def test_batch_deduplication_and_aliases(self):
        rows = [
            mention("a2", "ABENDWERK"),
            mention("a2", label="AW"),
            mention(index=0),
            mention(index=0),
            mention(name="Nova"),
        ]
        generate = Mock(return_value={"items": rows})
        result = competitors(OFFER, ANSWERS, generate)
        generate.assert_called_once()
        task, payload = generate.call_args.args
        self.assertIn("source_index", task)
        self.assertNotIn(RIVAL, task)
        self.assertEqual([a["id"] for a in payload["answers"]], ["a1", "a2"])
        self.assertEqual(
            result,
            [
                {
                    "id": "c1",
                    "name": "ABENDWERK",
                    "url": RIVAL,
                    "answer_ids": ["a1", "a2"],
                },
                {"id": "c2", "name": "Nova", "url": None, "answer_ids": ["a1"]},
            ],
        )

    def test_no_rivals_is_distinct_from_no_data(self):
        generate = Mock(return_value={"items": []})
        self.assertEqual(competitors(OFFER, ANSWERS, generate), [])
        with self.assertRaisesRegex(ValueError, "no_usable_answers"):
            competitors(OFFER, ANSWERS[2:], generate)
        generate.assert_called_once()

    def test_reject_ungrounded_mentions_and_sources(self):
        for row in (
            mention("a3", "Nova"),
            mention("a4"),
            mention("missing"),
            mention(name="Invented"),
            mention(name="Invented", label="Nova"),
            mention(name="Abend"),
            mention(name="workshop"),
            mention("a2", "KR"),
            mention("a2", "Kursraum"),
            mention("a2", "ABENDWERK", index=0),
            mention(index=-1),
            mention(index=True),
            mention(index=1),
            {**mention(), "url": RIVAL},
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                competitors(OFFER, ANSWERS, Mock(return_value={"items": [row]}))

    def test_one_alias_cannot_credit_two_competitors(self):
        rows = [
            mention(),
            mention(name="Nova"),
            mention(name="Nova", label="Abendwerk"),
        ]
        with self.assertRaisesRegex(ValueError, "ambiguous_alias"):
            competitors(OFFER, ANSWERS, Mock(return_value={"items": rows}))

    def test_link_must_belong_to_the_answer_with_the_mention(self):
        answers = [ANSWERS[0], {**ANSWERS[1], "sources": []}]
        rows = [mention("a2", "ABENDWERK", index=0)]
        with self.assertRaisesRegex(ValueError, "unknown_source"):
            competitors(OFFER, answers, Mock(return_value={"items": rows}))

    def test_bad_output_stops_after_one_call(self):
        for response in (None, [], {}, {"items": None}, {"items": [{}]}):
            generate = Mock(return_value=response)
            with self.subTest(response=response), self.assertRaises(ValueError):
                competitors(OFFER, ANSWERS, generate)
            generate.assert_called_once()

    def test_contract_limit_does_not_silently_drop_brands(self):
        names = [f"Workshop{i}" for i in range(25)]
        answers = [{**ANSWERS[0], "text": ", ".join(names)}]
        generate = Mock(return_value={"items": [mention(name=n) for n in names]})
        with self.assertRaisesRegex(ValueError, "too_many_competitors"):
            competitors(OFFER, answers, generate)

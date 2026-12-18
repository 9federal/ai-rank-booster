"""Regression coverage for independent planning, survey and competitor handoffs."""

import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import business_logic

from . import contracts, planning, sample
from .check_contract import InvalidAudit, validate_audit
from .runner import Services
from .team import ranked_competitors
from .test_check_contract import invoke
from .test_planning import QUESTIONS, TYPES, fetch, outputs
from .test_workflow import ApiCase

PROVIDERS = ["chatgpt_search", "google_ai_overviews"]
QUICK = {"providers": PROVIDERS, "depth": 1, "repeats": 1}
TWO_JOBS = {"providers": PROVIDERS, "depth": 3, "repeats": 2}


class PlanningBoundaryTest(unittest.TestCase):
    def test_stage_five_language_is_checked_before_multi_offer_deduplication(self):
        offers, jobs, prompts = outputs()
        raw = offers | jobs | prompts
        page = fetch(sample.URL)
        expected = planning.combined_plan(raw, sample.URL, page)
        for prompt in raw["prompts"]:
            prompt["language"] = offers["company"]["language"]
        self.assertEqual(planning.combined_plan(raw, sample.URL, page), expected)
        for mismatch in ("unrelated", None):
            raw["prompts"][-1]["language"] = mismatch
            with self.assertRaisesRegex(ValueError, "language_mismatch"):
                planning.combined_plan(raw, sample.URL, page)
            with self.assertRaisesRegex(ValueError, "language_mismatch"):
                planning.checkpoint(
                    {"extraction": offers, "jtbd": jobs}, "prompts", prompts
                )

    def test_normalize_before_counting_without_rewriting_provider_input(self):
        questions = [{"id": f"q{i}", "text": text} for i, text in enumerate(QUESTIONS)]
        questions.extend(
            [
                {"id": "space", "text": "  " + QUESTIONS[0].replace(" ", " \t")},
                {"id": "case", "text": QUESTIONS[1].upper()},
                {"id": "format", "text": QUESTIONS[2].replace("Wien", "Wi\u200ben")},
                {"id": "width", "text": QUESTIONS[3].replace("Wien", "Ｗien")},
            ]
        )
        original = deepcopy(questions)
        self.assertEqual(
            planning.estimate(questions, QUICK),
            {"questions": 6, "attempts": 12, "credits": 48},
        )
        self.assertEqual(questions, original)
        with self.assertRaisesRegex(ValueError, "^invalid_text$"):
            planning.estimate([{"id": "blank", "text": "\u200b \u2060"}], QUICK)
        with self.assertRaisesRegex(ValueError, "^depth_exceeded$"):
            planning.estimate(
                questions + [{"id": "more", "text": "Another venue?"}], QUICK
            )

    def test_grok_counts_as_an_attempt_without_olostep_credits(self):
        questions = [{"id": f"q{i}", "text": text} for i, text in enumerate(QUESTIONS)]
        for providers, attempts, credits in [
            (["grok"], 12, 0),
            ([*PROVIDERS, "grok"], 36, 96),
        ]:
            with self.subTest(providers=providers):
                self.assertEqual(
                    planning.estimate(
                        questions, {"providers": providers, "repeats": 2}
                    ),
                    {"questions": 6, "attempts": attempts, "credits": credits},
                )

    def test_cli_planning_schema_accepts_url_from_run_and_canonical_prompt_fields(self):
        code, out, err = invoke("--planning-schema")
        self.assertEqual((code, err), (0, ""))
        schema = json.loads(out)
        self.assertEqual(
            set(schema["required"]), {"company", "offers", "jobs", "prompts"}
        )
        self.assertIn("url", schema["properties"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(
            set(schema["$defs"]["Prompt"]["required"]),
            {"offer_id", "job_id", "prompt_id", "type", "text"},
        )
        self.assertIn("source_refs", schema["$defs"]["Scenario"]["required"])
        self.assertIn("url", planning.CombinedPlan.model_json_schema()["required"])
        self.assertEqual(
            set(json.loads(invoke("--schema")[1])), {"plan", "competitors", "report"}
        )


class PlanningBridgeTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.setup_app(Services(fetch=fetch))
        self.offers, self.jobs, self.prompts = outputs()
        self.combined = self.offers | self.jobs | self.prompts

    def submit(self, stage, data):
        return self.post(
            self.path + "/inputs/" + stage, {"run_id": self.uid, "data": data}
        )

    def enter(self, stage, data):
        response = self.submit(stage, data)
        self.assertEqual(response.status_code, 202, response.data)
        return self.tick()

    def test_linked_plan_rejects_mixed_duplicate_records_and_invisible_types(self):
        linked = contracts.validate_plan(self.combined, sample.URL)
        for problem, error in (
            ("duplicates", "mixed_question_sources"),
            ("question", "duplicate_question"),
            ("blank", "invalid_prompt_type"),
            ("equivalent", "duplicate_prompt_type"),
        ):
            with self.subTest(problem=problem):
                bad = deepcopy(linked)
                question = bad["questions"][1]
                if problem == "duplicates":
                    question["duplicates"] = [{"job_id": "foreign"}]
                elif problem == "question":
                    question["text"] = QUESTIONS[0].replace("Where", "Whe\u200bre")
                else:
                    question["links"][1]["type"] = (
                        "\u2060" if problem == "blank" else "DIS\u200bCOVER"
                    )
                with self.assertRaisesRegex(ValueError, "^" + error + "$"):
                    contracts.validate_plan(bad, sample.URL)

    def test_prompt_type_is_canonical_on_both_raw_and_linked_imports(self):
        second = self.prompts["prompts"][6]
        second["text"] = "  " + QUESTIONS[0].upper()
        expected = contracts.validate_plan(self.combined, sample.URL)
        for prompt in self.combined["prompts"]:
            prompt["prompt_type"] = prompt.pop("type")
        self.assertEqual(contracts.validate_plan(self.combined, sample.URL), expected)
        linked = deepcopy(expected)
        for q in linked["questions"]:
            for link in q["links"]:
                link["prompt_type"] = link.pop("type")
        self.start_audit("manual", config=TWO_JOBS)
        row = self.supply("plan", linked)
        self.assertEqual(row["plan"], expected)
        links = row["plan"]["questions"][0]["links"]
        self.assertEqual(links[1]["original_text"], second["text"])
        self.assertEqual([link["type"] for link in links], [TYPES[0]] * 2)

    def test_depth_three_spans_offers_and_charges_only_the_distinct_questions(self):
        for shared, count in ((True, 6), (False, 12)):
            with self.subTest(shared=shared):
                self.start_audit("manual", key=str(count), config=TWO_JOBS)
                combined = deepcopy(self.combined)
                if not shared:
                    for prompt in combined["prompts"][6:]:
                        prompt["text"] += " For an all-day workshop?"
                row = self.supply("plan", combined)
                self.assertEqual(row["error_code"], "awaiting_answers")
                self.assertEqual(
                    row["survey_estimate"],
                    {"questions": count, "attempts": count * 4, "credits": count * 16},
                )
                self.assertEqual(len(row["attempts"]), count * 4)
                self.assertEqual(
                    {
                        (link["offer_id"], link["job_id"], link["prompt_id"])
                        for q in row["plan"]["questions"]
                        for link in q["links"]
                    },
                    {
                        (p["offer_id"], p["job_id"], p["prompt_id"])
                        for p in combined["prompts"]
                    },
                )

    def test_depth_one_rejects_two_jobs_even_when_every_question_is_shared(self):
        self.start_audit("manual", config=QUICK)
        result = self.post(self.path + "/inputs/plan", {"data": self.combined})
        self.assertEqual(
            (result.status_code, result.json["error"]), (422, "depth_exceeded")
        )
        self.assertNotIn("plan", self.row())
        self.enter("offers", self.offers)
        self.enter("jobs", self.jobs)
        result = self.submit("prompts", self.prompts)
        self.assertEqual(
            (result.status_code, result.json["error"]), (422, "depth_exceeded")
        )
        self.assertEqual(self.row()["error_code"], "awaiting_prompts")
        callback = Mock(return_value=self.combined)
        self.setup_app(Services(fetch=fetch, business=SimpleNamespace(plan=callback)))
        row = self.start_audit("manual", key="automatic", config=QUICK)
        self.assertEqual(row["error_code"], "invalid_stage_data")
        self.assertNotIn("attempts", row)
        self.assertNotIn("survey", self.db.usage())
        callback.assert_called_once()

    def test_revised_jobs_keep_unchanged_ids_and_require_fresh_ids_for_edits(self):
        self.start_audit("manual", config=TWO_JOBS)
        self.enter("offers", self.offers)
        self.enter("jobs", self.jobs)
        self.assertEqual(self.post(self.path + "/review-jobs").status_code, 202)
        self.assertEqual(self.tick()["error_code"], "awaiting_jobs")
        edited = deepcopy(self.jobs)
        edited["jobs"][1]["core_job"] = "I want to host a training day."
        result = self.submit("jobs", edited)
        self.assertEqual(
            (result.status_code, result.json["error"]), (422, "job_id_reused")
        )
        self.assertEqual(self.row()["jtbd"], self.jobs)
        edited["jobs"][1]["job_id"] = "j3"
        self.assertEqual(self.enter("jobs", edited)["jtbd"], edited)
        stale = self.submit("prompts", self.prompts)
        self.assertEqual((stale.status_code, stale.json["error"]), (422, "unknown_job"))
        self.assertNotIn("survey", self.db.usage())
        for prompt in self.prompts["prompts"][6:]:
            prompt["job_id"] = "j3"
        row = self.enter("prompts", self.prompts)
        for question in row["plan"]["questions"]:
            self.assertEqual(
                [link["job_id"] for link in question["links"]], ["j1", "j3"]
            )

    def test_step_eight_handoff_preserves_aliases_and_excludes_them_from_rivals(self):
        self.start_audit(
            "manual", config={"providers": ["chatgpt_search"], "repeats": 1}
        )
        planned = self.supply("plan", self.combined)
        for slot in planned["attempts"]:
            reply = self.post(
                self.path + "/answers/" + slot["id"],
                {"status": "ok", "text": "TeamHub offers rooms.", "sources": []},
            )
            self.assertIn(reply.status_code, (200, 202))
        self.assertEqual(self.tick()["error_code"], "awaiting_competitors")
        handoff = self.client.get(
            self.path + "/handoff", headers=self.headers, base_url=self.origin
        ).json
        self.assertEqual(handoff["plan"]["offer"]["aliases"], ["TeamHub"])
        self.assertEqual(
            handoff["plan"]["offer"], planning.competitor_offer(planned["plan"])
        )
        self.assertEqual(
            contracts.validate_plan(handoff["plan"], sample.URL), handoff["plan"]
        )
        self.assertEqual(self.row()["plan"], planned["plan"])
        rival = {"id": "c1", "name": "TeamHub", "url": None, "answer_ids": ["a1"]}
        for name in ("TeamHub", "TEA\u200bMHUB", "\u2060"):
            result = self.post(
                self.path + "/inputs/competitors", {"data": [rival | {"name": name}]}
            )
            self.assertEqual(
                (result.status_code, result.json["error"]), (422, "ambiguous_brand")
            )
        self.supply("competitors", [])
        completed = self.supply(
            "report",
            {
                "coverage": {"planned": 6, "ok": 6, "error": 0, "no_overview": 0},
                "metrics": [
                    {
                        "brand": "Kursraum",
                        "mentioned": 6,
                        "recommended": 0,
                        "first": 0,
                        "cited": 0,
                    }
                ],
                "actions": [],
                "comparison": [],
            },
        )
        validate_audit(completed)
        with self.assertRaisesRegex(InvalidAudit, "competitors - ambiguous_brand"):
            validate_audit(completed | {"competitors": [rival]})


class RankedCompetitorTest(unittest.TestCase):
    def setUp(self):
        self.offer = sample.plan(None, None)["offer"]
        self.names = [f"Venue {i:02}" for i in range(1, 30)]
        self.names[2] = "venue 03"
        self.answers = [
            {"id": "a1", "status": "ok", "text": ", ".join(self.names), "sources": []},
            {
                "id": "a2",
                "status": "ok",
                "text": "Venue 28 and Venue 29",
                "sources": [{"url": sample.RIVAL}],
            },
            {"id": "a3", "status": "ok", "text": "Venue 29", "sources": []},
        ]

        def mention(name, aid="a1", index=None):
            return {
                "name": name,
                "label": name,
                "answer_id": aid,
                "source_index": index,
            }

        # Reverse the leading ties. Repeated mentions by a single answer
        # must not promote Venue 27 or crowd out a better-supported rival.
        self.items = [mention(name) for name in self.names[:23][::-1] + self.names[23:]]
        self.items.extend(mention("Venue 27") for _ in range(8))
        self.items.extend(
            [
                mention("Venue 29", "a3"),
                mention("Venue 28", "a2", 0),
                mention("Venue 29", "a2"),
            ]
        )

    def test_rank_by_distinct_answers_keep_all_evidence_and_generate_only_once(self):
        expected = {"items": deepcopy(self.items)}
        generate = Mock(return_value={"items": self.items})
        rivals, original = ranked_competitors(
            business_logic.competitors, self.offer, self.answers, generate
        )
        generate.assert_called_once()
        self.assertEqual(original, expected)
        self.assertEqual(len({m["name"] for m in original["items"]}), 29)
        self.assertEqual([r["id"] for r in rivals], [f"c{i}" for i in range(1, 25)])
        self.assertEqual(
            [r["name"] for r in rivals], ["Venue 29", "Venue 28", *self.names[:22]]
        )
        self.assertEqual(rivals[0]["answer_ids"], ["a1", "a2", "a3"])
        self.assertEqual(rivals[1]["answer_ids"], ["a1", "a2"])
        self.assertEqual(rivals[1]["url"], sample.RIVAL)
        self.assertTrue(all(r["answer_ids"] == ["a1"] for r in rivals[2:]))

    def test_unsupported_brand_outside_top_24_still_invalidates_the_extraction(self):
        # This label is verifiable but the proposed brand never appeared.
        self.items[25]["name"] = "Zed without evidence"
        generate = Mock(return_value={"items": self.items})
        with self.assertRaisesRegex(ValueError, "^unsupported_brand$"):
            ranked_competitors(
                business_logic.competitors, self.offer, self.answers, generate
            )
        generate.assert_called_once()

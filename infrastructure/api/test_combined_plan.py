"""Verify that combined and staged planning share one survey contract."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from . import sample
from .runner import Services
from .test_planning import QUESTIONS, fetch, outputs
from .test_workflow import ApiCase


class CombinedPlanTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.setup_app(Services(fetch=fetch))
        extraction, tasks, prompts = outputs()
        # Equivalent buyer questions from another offer must keep both links.
        prompts["prompts"][6]["text"] = "  " + QUESTIONS[0].upper().replace(" ", "  ")
        self.stages = {"offers": extraction, "jobs": tasks, "prompts": prompts}
        self.combined = extraction | tasks | prompts

    def staged(self):
        self.start_audit("manual", key="staged")
        for step, payload in self.stages.items():
            response = self.post(
                self.path + "/inputs/" + step, {"run_id": self.uid, "data": payload}
            )
            self.assertEqual(response.status_code, 202, response.json)
            row = self.tick()
        self.assertEqual(row["error_code"], "awaiting_answers")
        return row

    def reject(self, payload):
        before = self.db.usage()
        result = self.post(self.path + "/inputs/plan", {"data": payload})
        self.assertEqual(result.status_code, 422, result.json)
        row = self.row()
        self.assertEqual(row["error_code"], "awaiting_plan")
        for field in ("plan", "attempts", "extraction", "jtbd"):
            self.assertNotIn(field, row)
        self.assertEqual(self.db.usage(), before)
        self.assertFalse(self.worker.run_once())

    def test_api_and_callback_match_three_stages_with_one_cross_offer_schedule(self):
        reference = self.staged()
        self.start_audit("manual", key="combined")
        direct = self.supply("plan", self.combined)
        payload = deepcopy(self.combined)
        del payload["url"]
        callback = Mock(return_value=deepcopy(payload))
        self.setup_app(Services(fetch=fetch, business=SimpleNamespace(plan=callback)))
        generated = self.start_audit("manual", key="callback")
        callback.assert_called_once()
        self.assertEqual(callback.call_args.args[0], fetch(sample.URL))
        self.assertEqual(callback.return_value, payload)

        for row in (direct, generated):
            self.assertEqual(row["error_code"], "awaiting_answers")
            for key in ("plan", "attempts", "survey_estimate"):
                self.assertEqual(row[key], reference[key])
            self.assertEqual(row["plan"]["offer"]["url"], sample.URL)
            self.assertEqual(row["plan"]["offers"], self.combined["offers"])
            self.assertEqual(len(row["plan"]["questions"]), 6)
            self.assertEqual(len(row["attempts"]), 36)
            for i, question in enumerate(row["plan"]["questions"]):
                originals = self.combined["prompts"][i::6]
                self.assertEqual(question["id"], originals[0]["prompt_id"])
                self.assertEqual(question["text"], QUESTIONS[i])
                restored = deepcopy(question["links"])
                for link in restored:
                    link["text"] = link.pop("original_text", question["text"])
                self.assertEqual(restored, originals)
                attempts = [
                    a for a in row["attempts"] if a["question_id"] == question["id"]
                ]
                self.assertEqual({a["question_text"] for a in attempts}, {QUESTIONS[i]})
                self.assertEqual(
                    {(a["provider"], a["repeat"]) for a in attempts},
                    {(name, n) for name in row["config"]["providers"] for n in (1, 2)},
                )
        self.assertEqual(self.db.usage(), {"pages": 3, "survey": 108})

    def test_invalid_identity_and_page_evidence_never_leave_partial_checkpoints(self):
        self.start_audit("manual")
        self.reject(self.combined | {"url": sample.RIVAL})
        for section, index, field, value in (
            ("offers", 1, "offer_id", "o1"),
            ("offers", 1, "quotes", ["Fabricated source text"]),
            ("jobs", 1, "offer_id", "foreign"),
            ("prompts", 6, "offer_id", "o1"),
            ("prompts", 6, "job_id", "foreign"),
            ("prompts", 6, "text", "Where is TeamHub in Wien?"),
        ):
            with self.subTest(section=section, field=field):
                bad = deepcopy(self.combined)
                bad[section][index][field] = value
                self.reject(bad)
        del self.combined["url"]
        corrected = self.supply("plan", self.combined)
        self.assertEqual(corrected["plan"]["offer"]["url"], sample.URL)
        self.assertEqual(self.db.usage(), {"pages": 1, "survey": 36})

    def test_global_ids_are_required_even_when_prompts_would_be_merged(self):
        self.start_audit("manual")
        # Keep each offer internally consistent. Only cross-offer collisions remain.
        jobs = deepcopy(self.combined)
        jobs["jobs"][1]["job_id"] = "j1"
        for prompt in jobs["prompts"][6:]:
            prompt["job_id"] = "j1"
        self.reject(jobs)
        prompts = deepcopy(self.combined)
        prompts["prompts"][6]["prompt_id"] = "p1"
        self.reject(prompts)

    def test_budget_is_checked_after_deduplication_across_offers(self):
        self.start_audit("manual", config={"repeats": 5})
        distinct = deepcopy(self.combined)
        for prompt in distinct["prompts"][6:]:
            prompt["text"] += " For an all-day meeting?"
        self.reject(distinct)
        row = self.supply("plan", self.combined)
        self.assertEqual(row["progress"]["planned"], 90)
        self.assertEqual(self.db.usage(), {"pages": 1, "survey": 90})

    def test_mixed_fields_are_rejected_and_normalized_v1_plans_still_work(self):
        linked = self.staged()["plan"]
        legacy = sample.plan(None, None)
        self.start_audit("manual", key="mixed")
        for field in ("offer", "questions"):
            with self.subTest(field=field):
                self.reject(self.combined | {field: legacy[field]})
        self.reject(legacy | {"prompts": self.combined["prompts"]})
        self.reject(linked | {"prompts": self.combined["prompts"]})
        tampered = deepcopy(linked)
        tampered["questions"][0]["links"][1]["original_text"] = QUESTIONS[1]
        self.reject(tampered)
        self.assertEqual(self.supply("plan", linked)["plan"], linked)
        self.start_audit("manual", key="legacy")
        row = self.supply("plan", legacy)
        self.assertEqual(row["plan"], legacy)
        self.assertEqual(row["progress"]["planned"], 6)

    def test_invalid_callback_recovers_manually_without_another_generation(self):
        bad = deepcopy(self.combined)
        bad["prompts"][6]["offer_id"] = "o1"
        callback = Mock(return_value=bad)
        self.setup_app(Services(fetch=fetch, business=SimpleNamespace(plan=callback)))
        row = self.start_audit("manual")
        self.assertEqual(row["error_code"], "invalid_stage_data")
        self.assertNotIn("attempts", row)
        self.assertEqual(self.db.usage(), {"pages": 1})
        self.assertEqual(self.post(self.path + "/resume").status_code, 202)
        self.assertEqual(self.tick()["error_code"], "awaiting_plan")
        self.assertEqual(self.supply("plan", self.combined)["progress"]["planned"], 36)
        callback.assert_called_once()

"""Only a linked plan with no survey reservation can reopen for revision."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from infrastructure.ai_queries import build_attempts
from infrastructure.answer_storage import freeze_attempts

from . import planning, sample
from .contracts import validate_plan
from .runner import DEFAULT_CONFIG, Services
from .test_planning import fetch, outputs
from .test_workflow import ApiCase


class PlanningQuotaTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.offers, self.jobs, self.prompts = outputs()
        self.distinct = deepcopy(self.prompts)
        for prompt in self.distinct["prompts"][6:]:
            prompt["text"] += " For an all-day workshop?"
        self.limits = {"survey": 36, "analysis": 3, "pages": 2}

    def enter(self, step, data):
        result = self.post(
            self.path + "/inputs/" + step, {"run_id": self.uid, "data": data}
        )
        self.assertEqual(result.status_code, 202, result.json)
        return self.tick()

    def check_reopened(self, row, stage, expected):
        self.assertEqual(row["status"], "paused")
        self.assertEqual(row["stage"], stage)
        self.assertEqual(row["error_code"], expected)
        self.assertEqual(row["planning_error"], "quota_survey")
        self.assertTrue(row["manual_planning"])
        self.assertFalse(row["can_resume"])
        self.assertNotIn("plan", row)
        self.assertNotIn("attempts", row)
        self.assertEqual(row["answers"], [])
        self.assertFalse(self.worker.run_once())

    def test_staged_failure_keeps_jobs_for_revision_without_regenerating(self):
        generate = Mock(side_effect=[self.offers, self.jobs, self.distinct])
        self.setup_app(
            Services(
                fetch=fetch,
                generate=generate,
                planning_skills={k: k for k in planning.STAGES},
                limits=self.limits,
            )
        )
        row = self.start_audit("manual")
        self.check_reopened(row, "5", "awaiting_prompts")
        self.assertEqual(row["extraction"], self.offers)
        self.assertEqual(row["jtbd"], self.jobs)
        self.assertEqual(self.db.usage(), {"analysis": 3, "pages": 1})
        self.assertEqual(self.post(self.path + "/review-jobs").status_code, 202)
        self.assertEqual(self.tick()["error_code"], "awaiting_jobs")
        revised = self.enter("jobs", {"jobs": self.jobs["jobs"][:1]})
        self.assertEqual(revised["error_code"], "awaiting_prompts")
        saved = self.enter("prompts", {"prompts": self.distinct["prompts"][:6]})
        self.assertEqual(saved["error_code"], "awaiting_answers")
        self.assertIsNone(saved["planning_error"])
        self.assertEqual(saved["plan"]["offer"]["product"], "Delphi")
        self.assertEqual(len(saved["attempts"]), 36)
        self.assertEqual(self.db.usage(), self.limits | {"pages": 1})
        self.assertEqual(generate.call_count, 3)
        self.assertEqual(self.post(self.path + "/review-jobs").status_code, 409)

    def test_combined_callback_recovers_manually_after_prior_audit_used_quota(self):
        # Both plans fit the configured limit alone. Only 36 slots remain.
        limits = self.limits | {"survey": 72}
        self.setup_app(Services(fetch=fetch, limits=limits))
        self.start_audit("manual", key="first")
        smaller = self.offers | self.jobs | self.prompts
        self.supply("plan", smaller)
        callback = Mock(return_value=self.offers | self.jobs | self.distinct)
        self.setup_app(
            Services(
                fetch=fetch, limits=limits, business=SimpleNamespace(plan=callback)
            )
        )
        row = self.start_audit("manual", key="second")
        self.check_reopened(row, "3-5", "awaiting_plan")
        self.assertNotIn("extraction", row)
        self.assertNotIn("jtbd", row)
        self.assertEqual(self.db.usage(), {"pages": 2, "survey": 36})
        # Another oversize manual submission remains editable.
        row = self.supply("plan", self.offers | self.jobs | self.distinct)
        self.check_reopened(row, "3-5", "awaiting_plan")
        row = self.supply("plan", smaller)
        self.assertEqual(row["error_code"], "awaiting_answers")
        self.assertIsNone(row["planning_error"])
        self.assertEqual(row["progress"]["planned"], 36)
        self.assertEqual(self.db.usage(), {"pages": 2, "survey": 72})
        callback.assert_called_once()

    def test_existing_survey_reservation_cannot_be_discarded(self):
        self.db.create("reserved", sample.URL, DEFAULT_CONFIG, "manual")
        uid = self.db.claim()["audit_id"]
        plan = validate_plan(
            self.offers | self.jobs | self.prompts, sample.URL, fetch(sample.URL)
        )
        self.db.update(uid, stage="6", plan=plan)
        self.db.reserve(uid, "survey", 36, 36)
        self.assertFalse(self.db.pause_unreserved_plan(uid))
        self.assertEqual(self.db.get(uid)["plan"], plan)
        self.assertEqual(self.db.usage(), {"survey": 36})

    def test_existing_schedule_cannot_be_discarded_even_without_a_reservation(self):
        self.db.create("frozen", sample.URL, DEFAULT_CONFIG, "manual")
        uid = self.db.claim()["audit_id"]
        plan = validate_plan(
            self.offers | self.jobs | self.prompts, sample.URL, fetch(sample.URL)
        )
        questions = plan["questions"]
        attempts = freeze_attempts(
            questions, build_attempts(questions, **DEFAULT_CONFIG)
        )
        self.db.update(uid, stage="6", plan=plan, attempts=attempts)
        self.assertFalse(self.db.pause_unreserved_plan(uid))
        row = self.db.get(uid)
        self.assertEqual(row["plan"], plan)
        self.assertEqual(row["attempts"], attempts)

    def test_legacy_plan_keeps_its_quota_pause_and_can_resume_after_limit_increase(
        self,
    ):
        self.setup_app(Services(fetch=sample.fetch, limits=self.limits | {"survey": 5}))
        self.start_audit("manual")
        plan = sample.plan(None, None)
        row = self.supply("plan", plan)
        self.assertEqual(row["error_code"], "quota_survey")
        self.assertTrue(row["can_resume"])
        self.assertEqual(row["plan"], plan)
        self.assertNotIn("attempts", row)
        self.setup_app(Services(fetch=sample.fetch, limits=self.limits))
        self.assertEqual(self.post(self.path + "/resume").status_code, 202)
        self.assertEqual(self.tick()["error_code"], "awaiting_answers")
        self.assertEqual(self.db.usage(), {"survey": 6, "pages": 1})

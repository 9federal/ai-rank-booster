"""Two offers, independent stage outputs and real local API/storage boundaries."""

import time
from copy import deepcopy
from unittest.mock import Mock, patch

from infrastructure.ai_queries import normalize_answer
from infrastructure.integrations import olostep
from infrastructure.site_scraping._extract import extract

from . import planning, sample
from .check_contract import InvalidAudit, validate_audit
from .runner import Services
from .test_workflow import ApiCase

HTML = b"""<h1>Kursraum in Wien</h1>
<table><tr><th>Room</th><th>Hour</th><th>Day</th></tr>
<tr><td>Delphi</td><td>EUR 30</td><td></td></tr>
<tr><td>Venus</td><td></td><td>EUR 140</td></tr></table>"""
TYPES = ("discover", "compare", "constraints", "cost", "recommend", "alternatives")
QUESTIONS = (
    "Where in Wien can I book a room for my team?",
    "How do meeting venues in Wien compare?",
    "Which meeting rooms in Wien offer flexible hours?",
    "How much does a meeting space in Wien cost?",
    "What space would you recommend for a team meeting in Wien?",
    "What are some alternatives to hotel meeting rooms in Wien?",
)


def fetch(url):
    return {"url": url, "text": extract(HTML, "text/html", "utf-8"), "status": "ok"}


def outputs():
    company = {
        "brand": "Kursraum",
        "language": "en",
        "geography": ["Wien"],
        "aliases": ["TeamHub"],
        "positioning": None,
    }
    offers, jobs, prompts = [], [], []
    for i, name, quote in [
        (1, "Delphi", "Delphi | EUR 30 | —"),
        (2, "Venus", "Venus | — | EUR 140"),
    ]:
        offers.append(
            {
                "offer_id": f"o{i}",
                "name": name,
                "category": "Meeting room",
                "description": "Room for team meetings",
                "audience": ["Teams"],
                "features": [],
                "benefits": [],
                "prices": [],
                "terms": [],
                "limitations": [],
                "quotes": [quote],
            }
        )
        jobs.append(
            {
                "job_id": f"j{i}",
                "offer_id": f"o{i}",
                "segment": "Teams",
                "context": "The team needs a meeting space.",
                "trigger": None,
                "core_job": "I want to host a team meeting.",
                "higher_job": None,
                "desired_outcome": "We have a place to meet.",
                "success_criteria": ["Room available"],
                "source_refs": ["category"],
                "assumptions": ["Team meeting"],
            }
        )
        for kind, question in zip(TYPES, QUESTIONS, strict=True):
            prompts.append(
                {
                    "prompt_id": f"p{len(prompts) + 1}",
                    "type": kind,
                    "job_id": f"j{i}",
                    "offer_id": f"o{i}",
                    "text": question,
                }
            )
    return (
        {"url": sample.URL, "company": company, "offers": offers},
        {"jobs": jobs},
        {"prompts": prompts},
    )


class PlanningTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.offers, self.jobs, self.prompts = outputs()
        self.setup_app(Services(fetch=fetch))

    def submit(self, step, result, run_id=None):
        return self.post(
            self.path + "/inputs/" + step,
            {"run_id": run_id or self.uid, "data": result},
        )

    def enter(self, step, result):
        response = self.submit(step, result)
        self.assertEqual(response.status_code, 202, response.json)
        return self.tick()

    def download(self):
        return self.client.get(
            self.path + "/planning-input", base_url=self.origin, headers=self.headers
        ).json

    def reject(self, step, data, error):
        result = self.submit(step, data)
        self.assertEqual(
            (result.status_code, result.json["error"]), (422, error), result.json
        )
        self.assertNotIn("attempts", self.row())
        self.assertNotIn("survey", self.db.usage())
        self.assertFalse(self.worker.run_once())

    def test_from_html_to_operator_export_and_report_with_one_send_per_text(self):
        limits = {"analysis": 3, "survey": 120, "pages": 1, "olostep": 30}
        generate = Mock(side_effect=[self.offers, self.jobs, self.prompts])
        self.setup_app(
            Services(
                fetch=fetch,
                planning_skills={k: k for k in planning.STAGES},
                generate=generate,
                limits=limits,
                olostep_until=int(time.time()) + 600,
                olostep_key="simulation",
            )
        )
        row = self.start_audit(
            "manual", config={"providers": ["chatgpt_search"], "repeats": 1}
        )
        self.assertEqual(row["error_code"], "awaiting_answers")
        self.assertEqual(
            [call.args[0] for call in generate.call_args_list], list(planning.STAGES)
        )
        page, offers, combined = [call.args[1] for call in generate.call_args_list]
        self.assertEqual(
            page, {"url": sample.URL, "page_text": fetch(sample.URL)["text"]}
        )
        self.assertIn("Venus | — | EUR 140", page["page_text"])
        self.assertEqual(offers, self.offers)
        self.assertEqual(
            combined,
            {"company": offers["company"], "offers": offers["offers"], **self.jobs},
        )
        self.assertEqual(len(row["attempts"]), 6)
        questions = row["plan"]["questions"]
        for i, q in enumerate(questions):
            self.assertEqual(q["text"], QUESTIONS[i])
            self.assertEqual(
                q["links"],
                [
                    {k: v for k, v in p.items() if k != "text"}
                    for p in self.prompts["prompts"][i::6]
                ],
            )
        group = self.path + "/batches/chatgpt_search/1/"

        def collect(_key, _provider, _receipt, items, *, on_answer, before_request):
            before_request()
            for slot, _ in items:
                on_answer(
                    normalize_answer(
                        slot,
                        {"status": "ok", "text": "Local test result", "sources": []},
                    )
                )
            return []

        with (
            patch.object(olostep, "submit", return_value="test-batch") as send,
            patch.object(olostep, "collect", side_effect=collect),
        ):
            self.assertEqual(
                self.post(group + "submit", {"credits": 30}).status_code, 202
            )
            self.tick()
            self.assertEqual(
                [text for _, text in send.call_args.args[2]], list(QUESTIONS)
            )
            self.assertEqual(self.post(group + "collect").status_code, 202)
            collected = self.tick()
            self.assertEqual(collected["error_code"], "awaiting_competitors")
            send.assert_called_once()
        self.supply("competitors", [])
        done = self.supply(
            "report",
            {
                "coverage": {"planned": 6, "ok": 6, "error": 0, "no_overview": 0},
                "metrics": [
                    {
                        "brand": "Kursraum",
                        "mentioned": 0,
                        "recommended": 0,
                        "first": 0,
                        "cited": 0,
                    }
                ],
                "comparison": [],
                "actions": [],
            },
        )
        self.assertEqual(done["status"], "done")
        self.assertEqual(self.db.usage(), limits | {"survey": 6})
        self.assertEqual(len(done["attempt_log"]), 6)
        for i, event in enumerate(done["attempt_log"]):
            self.assertEqual(
                (
                    event["run_id"],
                    event["prompt_id"],
                    event["model"],
                    event["text"],
                    event["status"],
                    event["dispatch"],
                ),
                (
                    self.uid,
                    f"p{i + 1}",
                    "chatgpt_search",
                    QUESTIONS[i],
                    "ok",
                    "received",
                ),
            )
        self.assertEqual(validate_audit(done)["plan"], row["plan"])
        public = self.post(self.path + "/export", {"answer_ids": ["a1"]}).json["html"]
        self.assertIn(QUESTIONS[0], public)
        self.assertNotIn(QUESTIONS[1], public)
        self.assertNotIn("TeamHub", public)
        self.assertNotIn(self.uid, public)
        done["plan"]["questions"][0]["links"][1]["offer_id"] = "o1"
        with self.assertRaisesRegex(InvalidAudit, "offer_job_mismatch"):
            validate_audit(done)

    def test_downloads_are_scoped_and_manual_recovery_preserves_checkpoints(self):
        self.start_audit("manual")
        self.assertEqual(self.download()["page_text"], fetch(sample.URL)["text"])
        self.assertEqual(self.submit("jobs", self.jobs).status_code, 409)
        self.enter("offers", self.offers)
        self.assertEqual(self.download(), self.offers)
        self.assertEqual(self.submit("offers", self.offers).status_code, 409)
        self.post(self.path + "/stop")
        self.post(self.path + "/resume")
        self.assertEqual(self.tick()["error_code"], "awaiting_jobs")
        self.enter("jobs", self.jobs)
        self.assertEqual(
            self.download(),
            {
                "company": self.offers["company"],
                "offers": self.offers["offers"],
                **self.jobs,
            },
        )
        uid = self.uid
        self.start_audit("manual", key="second")
        self.assertEqual(self.submit("offers", self.offers, uid).status_code, 409)
        self.enter("offers", self.offers)
        self.enter("jobs", self.jobs)
        self.assertEqual(self.submit("prompts", self.prompts, uid).status_code, 409)
        self.prompts["prompts"][6]["text"] = (
            "  " + QUESTIONS[0].upper().replace(" ", "  ") + " "
        )
        row = self.enter("prompts", self.prompts)
        self.assertEqual(len(row["attempts"]), 36)
        self.assertEqual(row["attempts"][0]["question_text"], QUESTIONS[0])
        self.assertEqual(self.db.get(uid)["error_code"], "awaiting_prompts")

    def test_bad_ids_empty_results_and_leaks_stop_before_reservation(self):
        self.start_audit("manual")
        result = deepcopy(self.offers)
        result["company"]["language"] = None
        self.reject("offers", result, "missing_language")
        self.reject("offers", {**self.offers, "offers": []}, "no_offers")
        result = deepcopy(self.offers)
        result["company"]["geography"] = ["Wien", "Graz"]
        self.reject("offers", result, "ambiguous_geography")
        result = deepcopy(self.offers)
        result["offers"][1]["quotes"] = ["different page"]
        self.reject("offers", result, "quote_mismatch")
        self.enter("offers", self.offers)
        self.reject("jobs", {"jobs": []}, "no_jobs")
        for field, value, error in [
            ("offer_id", "o3", "unknown_offer"),
            ("job_id", "j2", "duplicate_id"),
            ("source_refs", ["terms"], "invalid_source_refs"),
        ]:
            bad = deepcopy(self.jobs)
            bad["jobs"][0][field] = value
            self.reject("jobs", bad, error)
        self.enter("jobs", self.jobs)
        self.reject("prompts", {"prompts": []}, "no_prompts")
        self.reject(
            "prompts", {"prompts": self.prompts["prompts"][:-1]}, "invalid_prompt_types"
        )
        for field, value, error in [
            ("offer_id", "o2", "offer_job_mismatch"),
            ("job_id", "j9", "unknown_job"),
            ("prompt_id", "p7", "duplicate_id"),
            ("type", TYPES[1], "duplicate_prompt_type"),
            ("text", "Welcher Raum in Graz?", "question_geography_mismatch"),
            ("text", "Kursraum in Wien?", "brand_in_question"),
            ("text", "TeamHub in Wien?", "brand_in_question"),
            ("text", "Delphi in Wien?", "product_in_question"),
            ("text", "Rooms at shop.example in Wien?", "domain_in_question"),
        ]:
            with self.subTest(field=field, value=value):
                bad = deepcopy(self.prompts)
                bad["prompts"][0][field] = value
                self.reject("prompts", bad, error)

    def test_new_pipeline_does_not_retry_model_after_invalid_input(self):
        self.offers["company"]["language"] = None
        generate = Mock(return_value=self.offers)
        self.setup_app(
            Services(
                fetch=fetch,
                planning_skills={k: k for k in planning.STAGES},
                generate=generate,
                limits={"analysis": 3, "survey": 120, "pages": 1},
            )
        )
        row = self.start_audit("manual")
        self.assertEqual(
            (row["error_code"], row["planning_error"]),
            ("awaiting_plan", "missing_language"),
        )
        self.offers["company"]["language"] = "en"
        self.assertEqual(
            self.enter("offers", self.offers)["error_code"], "awaiting_jobs"
        )
        generate.assert_called_once()

    def test_budget_counts_all_providers_and_repeats_after_dedup(self):
        self.start_audit("manual", config={"repeats": 5})
        self.enter("offers", self.offers)
        self.enter("jobs", self.jobs)
        for item in self.prompts["prompts"][6:]:
            item["text"] += " For a second day?"
        self.reject("prompts", self.prompts, "too_many_attempts")
        self.assertEqual(self.enter("prompts", outputs()[2])["progress"]["planned"], 90)

    def test_duplicates_inside_one_job_cannot_fake_six_types(self):
        self.start_audit("manual")
        self.enter("offers", self.offers)
        self.enter("jobs", self.jobs)
        self.prompts["prompts"][1]["text"] = QUESTIONS[0].replace(
            "Where", "Whe\u200bre"
        )
        self.reject("prompts", self.prompts, "duplicate_job_question")
        self.assertEqual(self.post(self.path + "/review-jobs").status_code, 202)
        self.assertEqual(self.tick()["error_code"], "awaiting_jobs")
        self.enter("jobs", {"jobs": self.jobs["jobs"][:1]})
        row = self.enter("prompts", {"prompts": outputs()[2]["prompts"][:6]})
        self.assertEqual(len(row["attempts"]), 36)
        self.assertEqual(row["plan"]["offer"]["product"], "Delphi")
        self.assertEqual(self.post(self.path + "/review-jobs").status_code, 409)

    def test_two_offers_and_three_jobs_keep_shared_and_distinct_questions(self):
        self.start_audit("manual")
        self.enter("offers", self.offers)
        self.jobs["jobs"].append(
            {
                **self.jobs["jobs"][1],
                "job_id": "j3",
                "core_job": "I want to host an all-day workshop.",
            }
        )
        self.enter("jobs", self.jobs)
        for i, prompt in enumerate(self.prompts["prompts"][6:]):
            self.prompts["prompts"].append(
                {
                    **prompt,
                    "job_id": "j3",
                    "prompt_id": f"p{i + 13}",
                    "text": "For an all-day workshop, " + prompt["text"],
                }
            )
        row = self.enter("prompts", self.prompts)
        self.assertEqual(row["progress"]["planned"], 72)
        questions = row["plan"]["questions"]
        self.assertEqual([len(q["links"]) for q in questions], [2] * 6 + [1] * 6)
        self.assertEqual(
            {link["prompt_id"] for q in questions for link in q["links"]},
            {f"p{i + 1}" for i in range(18)},
        )

    def test_quote_checks_also_apply_to_direct_plans(self):
        row = self.start_audit("manual")
        for step, output in zip(planning.STAGES, outputs(), strict=True):
            row.update(planning.checkpoint(row, step, output))
        plan = row["plan"]
        plan["offers"][1]["quotes"] = ["fabricated"]
        response = self.post(self.path + "/inputs/plan", {"data": plan})
        self.assertEqual(
            (response.status_code, response.json["error"]), (422, "quote_mismatch")
        )
        self.assertNotIn("survey", self.db.usage())

    def test_existing_single_offer_handoff_also_coalesces_text_without_losing_ids(self):
        self.start_audit("manual")
        plan = sample.plan(None, None)
        plan["jobs"].append({**plan["jobs"][0], "id": "j2"})
        duplicate = {
            **plan["questions"][0],
            "id": "q2",
            "job_id": "j2",
            "text": sample.QUESTION.lower(),
        }
        plan["questions"].append(duplicate)
        row = self.supply("plan", plan)
        self.assertEqual(len(row["attempts"]), 6)
        self.assertEqual(row["plan"]["questions"][0]["duplicates"], [duplicate])

    def test_large_plan_rejected_before_generating_questions(self):
        self.start_audit("manual")
        original = self.offers["offers"][0]
        self.offers["offers"] = [{**original, "offer_id": f"o{i}"} for i in range(20)]
        self.enter("offers", self.offers)
        jobs = [
            {**self.jobs["jobs"][0], "job_id": f"j{i}", "offer_id": f"o{i // 3}"}
            for i in range(60)
        ]
        self.reject("jobs", {"jobs": jobs}, "too_many_jobs")
        self.reject(
            "jobs",
            {"jobs": [{**job, "offer_id": "o1"} for job in jobs[:4]]},
            "too_many_scenarios",
        )

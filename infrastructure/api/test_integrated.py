"""One audit across the merged branches. All external responses are simulated."""

import os
import time
from dataclasses import replace
from unittest.mock import Mock, patch

from infrastructure.ai_queries import normalize_answer
from infrastructure.deployment.__main__ import configure
from infrastructure.integrations import olostep

from . import planning, sample
from .check_contract import validate_audit
from .test_planning import QUESTIONS, fetch, outputs
from .test_workflow import ApiCase


class IntegratedAudit(ApiCase):
    def setUp(self):
        super().setUp()
        with patch.dict(os.environ, {
            "GEOLAB_BUSINESS_MODULE": "business_logic",
            "GEOLAB_PLANNING_SKILLS": "1",
            "GEOLAB_CODEX_CALLS": "6",
            "GEOLAB_FETCH": "1",
        }, clear=True):
            services = configure(local=True)
        self.catalog, jobs, prompts = outputs()
        self.jobs = {"jobs": jobs["jobs"][1:]}
        self.prompts = {"prompts": [dict(p, language="en") for p in prompts["prompts"][6:]]}
        self.generate = Mock(side_effect=self.analysis)
        self.fetch = Mock(side_effect=lambda url: fetch(url) if url == sample.URL else sample.fetch(url))
        self.setup_app(replace(
            services, fetch=self.fetch, generate=self.generate,
            olostep_key="offline", olostep_until=int(time.time()) + 600,
            limits={**services.limits, "olostep": 30},
        ))

    def analysis(self, task, data):
        if "page_text" in data:
            return self.catalog
        if "offers" in data:
            self.assertEqual([o["name"] for o in data["offers"]], ["Venus"])
            return self.prompts if "jobs" in data else self.jobs
        if "offer" in data:
            self.assertEqual(data["offer"]["product"], "Venus")
            return {"items": [{"name": "Abendwerk", "label": "Abendwerk",
                               "answer_id": "a1", "source_index": 0}]}
        if "competitor" in data:
            self.assertEqual(data["pages"][0]["url"], sample.RIVAL)
            return {"items": [{"field": "price", "value": "€30 per session",
                               "quote": "€30 per session.", "page_index": 0}]}
        self.assertEqual(data["comparison"][0]["price"], "€30 per session")
        return {
            "classifications": {
                a["id"]: {"first": "c1" if a["id"] == "a1" else None, "also_recommended": []}
                for a in data["answers"]
            },
            "comparison": {},
            "actions": [{
                "action": "State opening hours.",
                "evidence": [{"answer_id": "a1", "quote": "I recommend Abendwerk.", "fact_index": 0}],
            }],
        }

    def test_select_second_offer_survey_compare_and_export(self):
        row = self.start_audit("manual", config={"providers": ["chatgpt_search"], "repeats": 1})
        self.assertEqual(row["error_code"], "awaiting_offer")
        self.assertNotIn("attempts", row)
        self.assertEqual(self.generate.call_count, 1)
        select = self.path + "/inputs/offer"
        self.assertEqual(self.post(select, {"offer_id": "unknown"}).status_code, 422)
        self.assertEqual(self.post(select, {"offer_id": "o2"}).status_code, 202)
        self.assertEqual(self.post(select, {"offer_id": "o1"}).status_code, 409)
        row = self.tick()
        self.assertEqual(row["error_code"], "awaiting_answers")
        self.assertEqual(row["plan"]["offer"]["product"], "Venus")
        self.assertEqual(len(row["attempts"]), 6)

        def collect(key, provider, receipt, items, *, on_answer, before_request):
            before_request()
            for attempt, _ in items:
                data = {"status": "ok", "text": "No recommendation.", "sources": []}
                if attempt["id"] == "a1":
                    data.update(text="I recommend Abendwerk.",
                                sources=[{"title": "Price", "url": sample.RIVAL}])
                on_answer(normalize_answer(attempt, data))
            return []

        group = self.path + "/batches/chatgpt_search/1/"
        with (patch.object(olostep, "submit", return_value="offline") as send,
              patch.object(olostep, "collect", side_effect=collect)):
            self.assertEqual(self.post(group + "submit", {"credits": 30}).status_code, 202)
            self.tick()
            self.assertEqual([text for _, text in send.call_args.args[2]], list(QUESTIONS))
            self.assertEqual(self.post(group + "collect").status_code, 202)
            row = self.tick()
            send.assert_called_once()
        self.assertEqual(row["status"], "done", row.get("error_code"))
        self.assertEqual(len(row["answers"]), 6)
        self.assertEqual(row["competitors"][0]["answer_ids"], ["a1"])
        self.assertEqual(row["comparison"][0]["evidence"][0]["url"], sample.RIVAL)
        self.assertEqual(validate_audit(row)["report"]["comparison"], row["comparison"])
        self.assertEqual(row["report"]["metrics"][1], {
            "brand": "Abendwerk", "mentioned": 1, "recommended": 1, "first": 1, "cited": 1,
        })
        self.assertEqual(row["report_evidence"]["Abendwerk"]["first"], ["a1"])
        self.assertIn("€30 per session.", row["report"]["actions"][0]["observation"])
        self.assertNotIn("report_evidence", row["report"])
        self.assertEqual(self.generate.call_count, 6)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertFalse(self.worker.run_once())

    def test_operator_can_pick_without_ai_keys(self):
        with patch.dict(os.environ, {"GEOLAB_FETCH": "1"}, clear=True):
            self.setup_app(replace(configure(local=True), fetch=self.fetch))
        self.start_audit("manual")
        response = self.post(self.path + "/inputs/offers",
                             {"run_id": self.uid, "data": self.catalog})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(self.tick()["error_code"], "awaiting_offer")
        selected = self.post(self.path + "/inputs/offer", {"offer_id": "o2"})
        self.assertEqual(selected.status_code, 202)
        row = self.tick()
        self.assertEqual(row["error_code"], "awaiting_jobs")
        self.assertEqual([o["name"] for o in row["extraction"]["offers"]], ["Venus"])
        self.assertEqual(self.db.usage(), {"pages": 1})

    def test_wrong_language_never_reaches_scheduler(self):
        self.prompts["prompts"][0]["language"] = "de"
        audit = {"url": sample.URL, "page": fetch(sample.URL),
                 "extraction": self.catalog, "jtbd": self.jobs, "config": {}}
        with self.assertRaisesRegex(ValueError, "language_mismatch"):
            planning.checkpoint(audit, "prompts", self.prompts)

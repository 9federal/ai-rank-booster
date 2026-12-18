"""Judge restarts with a real SQL ledger and a simulated Olostep HTTP boundary."""

import json
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from infrastructure.api import sample
from infrastructure.api.runner import Services
from infrastructure.api.team import Team
from infrastructure.api.test_planning import fetch, outputs
from infrastructure.api.test_workflow import local_store
from infrastructure.database import QuotaExceeded, Stopped, Store
from infrastructure.database.judge import Judges
from infrastructure.integrations import olostep
from infrastructure.integrations.codex import AnalysisUnavailable

from . import ProviderPaused, cloud


class Crash(BaseException):
    """Simulate process loss without running the audit's error handlers."""


def report(plan, answers, competitors, pages, generate):
    return {
        "coverage": {"planned": 12, "ok": 12, "error": 0, "no_overview": 0},
        "metrics": [
            {
                "brand": plan["offer"]["brand"],
                "mentioned": 0,
                "recommended": 0,
                "first": 0,
                "cited": 0,
            }
        ],
        "comparison": [],
        "actions": [],
    }


class CloudTest(unittest.TestCase):
    def setUp(self):
        self.store = local_store(self)
        self.store.acquire_worker_lock()
        self.now = int(time.time())
        self.enterContext(
            patch.object(cloud, "time", SimpleNamespace(time=lambda: self.now))
        )
        self.enterContext(patch.object(olostep, "_request", self.request))
        self.pending = False
        self.balance = 48
        self.posts, self.reads, self.retrieved = [], [], []
        self.before = lambda path: None
        self.after = lambda path: None
        self.offers, self.jobs, self.prompts = outputs()
        del self.offers["offers"][1:]
        del self.jobs["jobs"][1:]
        del self.prompts["prompts"][6:]
        self.plan = Mock(return_value=self.offers | self.jobs | self.prompts)
        self.services = Services(
            cloud=True,
            business=SimpleNamespace(
                plan=self.plan,
                competitors=Mock(return_value=[]),
                report=Mock(side_effect=report),
            ),
            fetch=Mock(side_effect=fetch),
            olostep_key="simulation",
            olostep_until=self.now + 3600,
            limits={"survey": 12, "olostep": 48, "analysis": 3, "pages": 6},
        )
        self.uid = self.create("selected")

    def create(self, key, config=None):
        return self.store.create(key, sample.URL, config or cloud.CONFIG, "manual")[
            "audit_id"
        ]

    def restart(self):
        dsn = self.store._db._dsn
        self.store.close()
        self.store = Store(dsn)
        self.addCleanup(self.store.close)
        self.store.acquire_worker_lock()

    def tick(self, worked=True):
        worker = cloud.CloudWorker(self.store, self.services)
        self.assertEqual(worker.run_once(self.uid), worked)
        return self.store.get(self.uid)

    def request(self, key, path, payload=None, *, before_request=None):
        self.assertEqual(key, "simulation")
        self.before(path)
        before_request()
        if payload is not None:
            self.assertEqual(path, "/v1/batches")
            self.assertEqual(self.store.usage()["olostep"], 48)
            self.assertEqual(self.store.usage()["survey"], 12)
            self.posts.append(payload)
            self.balance -= 30 if len(self.posts) == 1 else 18
            self.after(path)
            return {"id": "receipt" + str(len(self.posts))}
        self.reads.append(path)
        self.after(path)
        if path == "/user/credits/info":
            return {
                "active_subscription": {"id": "SUB_BASE"},
                "credits": self.balance,
                "allow_usage": True,
            }
        if path.startswith("/v1/retrieve?"):
            key = parse_qs(urlsplit(path).query)["retrieve_id"][0]
            self.retrieved.append(key)
            return {
                "json_content": json.dumps(
                    {"answer_markdown": "Answer for " + key, "web_searched": True}
                )
            }
        receipt = path.split("/")[3]
        batch = self.posts[int(receipt[-1]) - 1]
        if "/items?" in path:
            return {
                "id": receipt,
                "status": "completed",
                "items": [
                    {**item, "retrieve_id": item["custom_id"]}
                    for item in reversed(batch["items"])
                ],
            }
        return {
            "id": receipt,
            "parser": batch["parser"]["id"],
            "status": "in_progress" if self.pending else "completed",
            "total_urls": 6,
        }

    def test_selected_only_durable_due_time_and_exact_attempts(self):
        other = self.create("different")
        self.pending = True
        row = self.tick()
        self.assertEqual(row["error_code"], "cloud_poll")
        self.assertEqual(self.store.get(other)["status"], "queued")
        self.assertEqual(self.store.usage(), {"pages": 1, "olostep": 48, "survey": 12})
        self.assertEqual(len(self.posts), 2)
        for i, batch in enumerate(self.posts):
            self.assertEqual(
                [item["custom_id"] for item in batch["items"]],
                [a["id"] for a in row["attempts"][i::2]],
            )
            self.assertEqual(
                [
                    parse_qs(urlsplit(item["url"]).query)["q"][0]
                    for item in batch["items"]
                ],
                [p["text"] for p in self.prompts["prompts"]],
            )
            self.assertNotIn("Kursraum", json.dumps(batch))
        self.pending = False
        self.restart()
        reads = list(self.reads)
        self.tick(False)
        self.assertEqual(self.reads, reads)
        self.now = row["cloud_poll_at"]
        self.services = replace(self.services, olostep_until=0)
        row = self.tick()
        self.assertEqual(row["status"], "done")
        self.assertEqual(len(row["answers"]), 12)
        self.assertTrue(all(a["origin"] == "olostep" for a in row["answers"]))
        self.assertTrue(
            all(a["text"] == "Answer for " + a["id"] for a in row["answers"])
        )
        self.assertEqual(self.store.get(other)["status"], "queued")
        self.tick(False)
        self.assertEqual(len(self.posts), 2)
        self.plan.assert_called_once()
        self.services.fetch.assert_called_once()
        self.services.business.report.assert_called_once()

    def test_budget_is_atomic_before_any_provider_request(self):
        self.services.limits["olostep"] = 47
        self.assertEqual(self.tick()["error_code"], "quota_olostep")
        self.assertEqual(self.store.usage(), {"pages": 1})
        self.assertEqual(self.posts + self.reads, [])
        self.tick(False)
        self.uid = self.create("no_attempts")
        self.services.limits.update(olostep=48, survey=11)
        self.assertEqual(self.tick()["error_code"], "quota_survey")
        self.assertEqual(self.store.usage(), {"pages": 2})
        self.assertEqual(self.posts + self.reads, [])

    def test_external_balance_must_cover_both_groups_before_first_post(self):
        self.balance = 47
        self.assertEqual(self.tick()["error_code"], "quota_exceeded")
        self.assertEqual(self.reads, ["/user/credits/info"])
        self.assertEqual(self.posts, [])
        self.tick(False)

    def test_reject_wrong_config_multiple_products_or_short_plan(self):
        with self.assertRaises(ValueError):
            cloud.CloudWorker(self.store, replace(self.services, cloud=False))
        self.uid = self.create("bad", {"providers": ["grok"], "repeats": 1})
        self.assertEqual(self.tick()["status"], "failed")
        self.services.fetch.assert_not_called()
        self.uid = self.create("offers")
        self.plan.return_value = outputs()[0] | self.jobs | self.prompts
        self.assertEqual(self.tick()["status"], "failed")
        self.uid = self.create("jobs")
        offers, jobs, prompts = outputs()
        self.plan.return_value = offers | jobs | prompts
        self.assertIn(self.tick()["status"], ("failed", "paused"))
        self.uid = self.create("few")
        self.plan.return_value = sample.plan(None, None)
        self.assertEqual(self.tick()["status"], "failed")
        self.assertEqual(self.posts + self.reads, [])
        self.assertNotIn("survey", self.store.usage())

    def test_crash_after_joint_reservation_before_first_dispatch(self):
        with (
            patch.object(cloud._CloudAudit, "_submit", side_effect=Crash),
            self.assertRaises(Crash),
        ):
            self.tick()
        self.assertEqual(self.store.usage()["olostep"], 48)
        self.restart()
        self.assertEqual(self.tick()["status"], "done")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(self.store.usage()["olostep"], 48)

    def test_crash_after_receipt_before_second_batch(self):
        record = self.store.record_batch_receipt

        def finish(*args):
            record(*args)
            raise Crash()

        with (
            patch.object(self.store, "record_batch_receipt", finish),
            self.assertRaises(Crash),
        ):
            self.tick()
        self.restart()
        self.assertEqual(self.tick()["status"], "done")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(len(set(self.retrieved)), 12)
        self.assertEqual(self.store.usage()["olostep"], 48)

    def test_missing_receipt_never_posts_again(self):
        with (
            patch.object(self.store, "record_batch_receipt", side_effect=Crash),
            self.assertRaises(Crash),
        ):
            self.tick()
        self.restart()
        row = self.tick()
        self.assertEqual(row["error_code"], "submission_unknown")
        self.assertEqual(row["status"], "paused")
        self.tick(False)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.store.usage()["olostep"], 48)

    def test_timeout_after_post_is_not_a_retryable_read(self):
        def timeout(path):
            if path == "/v1/batches":
                raise ProviderPaused("timeout")

        self.after = timeout
        row = self.tick()
        self.assertEqual(row["error_code"], "submission_unknown")
        self.assertEqual(row["batches"]["chatgpt_search:1"]["state"], "unknown")
        self.restart()
        self.tick(False)
        self.assertEqual(len(self.posts), 1)

    def test_restart_after_partial_collection_reuses_saved_evidence(self):
        def interrupt(path):
            if len(self.retrieved) == 8:
                raise Crash()

        self.before = interrupt
        with self.assertRaises(Crash):
            self.tick()
        self.restart()
        before = self.store.get(self.uid)
        self.assertEqual(len(before["answers"]), 8)
        self.before = lambda path: None
        row = self.tick()
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["answers"][:8], before["answers"])
        self.assertEqual(self.reads.count("/v1/batches/receipt1"), 1)
        self.assertEqual(len(self.retrieved), 12)
        self.assertEqual(len(set(self.retrieved)), 12)
        self.assertEqual(len(self.posts), 2)

    def _slow_google(self, key, path, *args, **kwargs):
        result = self.request(key, path, *args, **kwargs)
        if path.endswith("receipt2") and self.pending:
            result["status"] = "in_progress"
        elif path.endswith("receipt1"):
            result["status"] = "completed"
        elif "/receipt2/items?" in path and self.pending:
            result["items"] = result["items"][:-1]
        return result

    def test_slow_google_progress_then_restart_uses_only_new_retrievals(self):
        self.pending = True
        with patch.object(olostep, "_request", self._slow_google):
            for expected in [6, 6, 11]:
                row = self.tick()
                self.assertEqual(len(row["answers"]), expected)
                self.now = row["cloud_poll_at"]
            self.restart()
            self.pending = False
            row = self.tick()
        self.assertEqual(row["status"], "done")
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(len(set(self.retrieved)), 12)
        self.assertEqual(len(self.retrieved), 12)

    def test_empty_early_probe_keeps_both_receipts_for_the_next_poll(self):
        self.pending = True

        def unpublished(key, path, *args, **kwargs):
            result = self.request(key, path, *args, **kwargs)
            if path.endswith("receipt1"):
                result["completed_urls"] = 0
            elif "/items?" in path:
                # The optional item endpoint may lag behind the batch status.
                return {"id": result["id"], "status": "in_progress"}
            return result

        with patch.object(olostep, "_request", unpublished):
            for _ in range(3):
                row = self.tick()
                self.assertEqual(row["error_code"], "cloud_poll")
                self.assertEqual(row["answers"], [])
                self.now = row["cloud_poll_at"]
        self.assertEqual(
            [p for p in self.reads if "/items?" in p],
            ["/v1/batches/receipt2/items?status=completed"],
        )
        self.restart()
        self.pending = False
        row = self.tick()
        self.assertEqual(row["status"], "done")
        self.assertEqual(len(row["answers"]), 12)
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(len(self.retrieved), 12)

    def test_bad_optional_listing_falls_back_to_status_checks_for_one_group(self):
        self.pending = True

        def malformed(key, path, *args, **kwargs):
            result = self.request(key, path, *args, **kwargs)
            if "/receipt1/items?" in path and self.pending:
                result["items"][0].pop("retrieve_id")
            return result

        with patch.object(olostep, "_request", malformed):
            for expected in [0, 0, 6, 6, 6, 6]:
                row = self.tick()
                self.assertEqual(row["error_code"], "cloud_poll")
                self.assertEqual(len(row["answers"]), expected)
                self.now = row["cloud_poll_at"]
                if row["cloud_polls"] == 3:
                    self.restart()
            self.assertEqual(sum("/receipt1/items?" in p for p in self.reads), 1)
            self.assertTrue(row["batches"]["chatgpt_search:1"]["status_only"])
            self.pending = False
            row = self.tick()
        self.assertEqual(row["status"], "done")
        self.assertEqual(len(self.retrieved), 12)
        self.assertEqual(len(set(self.retrieved)), 12)
        self.assertEqual(len(self.posts), 2)

    def test_stalled_item_closes_as_explicit_local_timeout_and_keeps_receipt(self):
        self.pending = True

        def partial(*args):
            data = report(*args)
            data["coverage"].update(ok=11, error=1)
            return data

        self.services.business.report.side_effect = partial
        with (
            patch.object(olostep, "_request", self._slow_google),
            patch.object(cloud, "MAX_POLLS", 3),
        ):
            for _ in range(2):
                self.now = self.tick()["cloud_poll_at"]
            row = self.tick()
        self.assertEqual(row["status"], "partial")
        self.assertTrue(row["cloud_collection_closed"])
        self.assertEqual(row["batches"]["google_ai_overviews:1"]["id"], "receipt2")
        self.assertEqual(row["batches"]["google_ai_overviews:1"]["state"], "submitted")
        self.assertEqual(
            [a.get("error_code") for a in row["answers"] if a["status"] == "error"],
            ["collection_timeout"],
        )
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(len(self.retrieved), 11)

    def test_transient_get_is_bounded(self):
        def timeout(path):
            if path.endswith("receipt2"):
                raise ProviderPaused("timeout")

        self.after = timeout
        with patch.object(cloud, "MAX_POLLS", 2):
            self.assertEqual(self.tick()["error_code"], "cloud_poll")
            self.now += cloud.POLL_SECONDS
            row = self.tick()
        self.assertEqual(row["error_code"], "collection_timeout")
        self.assertEqual(len(row["answers"]), 6)
        self.tick(False)
        self.assertEqual(len(self.posts), 2)

    def test_invalid_receipt_stops_permanently(self):
        def reject(path):
            if path.endswith("receipt1"):
                raise ProviderPaused("batch_mismatch")

        self.after = reject
        self.assertEqual(self.tick()["error_code"], "batch_mismatch")
        self.restart()
        self.tick(False)
        self.assertEqual(len(self.posts), 2)

    def test_stop_between_balance_check_and_post(self):
        def stop(path):
            if path == "/v1/batches":
                self.services.halted.set()

        self.before = stop
        self.assertEqual(self.tick()["error_code"], "live_stopped")
        self.assertEqual(self.reads, ["/user/credits/info"])
        self.assertEqual(self.posts, [])
        self.tick(False)

    def test_stop_during_post_keeps_receipt_and_sends_nothing_else(self):
        judge = self.judge()

        def stop(path):
            if path == "/v1/batches":
                judge.stop()

        self.after = stop
        row = self.tick()
        self.assertEqual(row["error_code"], "live_stopped")
        self.assertEqual(row["batches"]["chatgpt_search:1"]["id"], "receipt1")
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.reads, ["/user/credits/info"])

    def judge(self):
        self.services = replace(
            self.services, generate=Mock(), limits=cloud.COST.copy()
        )
        judge = Judges(self.store, self.services)
        self.uid = judge.start("owner", "new", sample.URL)["audit_id"]
        return judge

    def test_judge_stop_during_get_keeps_only_the_in_flight_result(self):
        judge = self.judge()

        def stop(path):
            if path.startswith("/v1/retrieve?"):
                judge.stop()

        self.after = stop
        row = self.tick()
        self.assertEqual(row["error_code"], "live_stopped")
        self.assertEqual(len(row["answers"]), 1)
        self.assertEqual(len(self.retrieved), 1)
        self.assertIsNone(judge.active())
        self.tick(False)

    def test_model_allowance_must_cover_five_calls_before_first_generation(self):
        self.judge()
        self.plan.side_effect = lambda page, generate: generate("Task", page)
        self.services.generate.check_allowance.side_effect = AnalysisUnavailable(
            "analysis_quota_unavailable"
        )
        self.assertEqual(self.tick()["error_code"], "analysis_unavailable")
        self.services.generate.check_allowance.assert_called_once_with(required=5)
        self.services.generate.assert_not_called()
        self.assertEqual(self.store.usage(), {"pages": 1})
        self.assertEqual(self.posts + self.reads, [])

    def test_analysis_and_page_limits_apply_to_each_pilot(self):
        def too_many_calls(page, generate):
            for _ in range(6):
                generate("Task", page)

        self.services = replace(
            self.services,
            generate=Mock(return_value={}),
            limits={"analysis": 250, "pages": 1250},
        )
        self.plan.side_effect = too_many_calls
        self.assertEqual(self.tick()["error_code"], "quota_analysis")
        self.assertEqual(self.services.generate.call_count, 5)
        self.assertEqual(self.store.usage(), {"pages": 1, "analysis": 5})
        self.uid = self.create("pages")
        row = self.store.claim_cloud(self.uid, self.now)
        audit = cloud._CloudAudit(self.store, self.services, row)
        for _ in range(25):
            audit.save(page=audit.fetch(sample.URL))
        with self.assertRaises(QuotaExceeded):
            audit.fetch(sample.URL)
        self.assertEqual(self.store.usage()["pages"], 26)

    def test_interrupted_generation_is_not_replayed(self):
        self.plan.side_effect = lambda page, generate: generate("Task", page)
        self.services = replace(self.services, generate=Mock(side_effect=Crash))
        with self.assertRaises(Crash):
            self.tick()
        self.restart()
        row = self.tick()
        self.assertEqual(row["error_code"], "operation_unknown")
        self.services.generate.assert_called_once()
        self.assertEqual(self.store.usage(), {"analysis": 1, "pages": 1})
        self.tick(False)

    def test_three_planning_stages_resume_between_model_calls_without_rebilling(self):
        calls = []

        def generate(task, payload):
            calls.append((task, self.store.get(self.uid)["stage"]))
            return {"offers": self.offers, "jobs": self.jobs, "prompts": self.prompts}[
                task
            ]

        def plan(page, generate):
            offers = generate("offers", page)
            jobs = generate("jobs", offers)
            if self.plan.call_count == 1:
                raise Crash()
            return offers | jobs | generate("prompts", offers | jobs)

        self.plan.side_effect = plan
        self.services = replace(self.services, generate=generate)
        with self.assertRaises(Crash):
            self.tick()
        self.restart()
        self.assertEqual(self.store.usage()["analysis"], 2)
        self.assertEqual(len(self.store.get(self.uid)["cloud_outputs"]), 2)
        row = self.tick()
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["cloud_outputs"], [])
        self.assertEqual(calls, [("offers", "3"), ("jobs", "4"), ("prompts", "5")])
        self.assertEqual(self.store.usage()["analysis"], 3)

    def test_team_bridge_recovers_after_each_of_five_analysis_responses(self):
        import business_logic

        def rivals(offer, answers, generate):
            return generate("Rivals", {"offer": offer, "answers": answers})["items"]

        self.judge()
        self.services = replace(
            self.services, business=Team(SimpleNamespace(competitors=rivals, report=business_logic.report))
        )
        final = report({"offer": self.offers["company"]}, [], [], [], None)
        labels = {
            "classifications": {
                f"a{i}": {"first": None, "also_recommended": []}
                for i in range(1, 13)
            },
            "comparison": {},
            "actions": [],
        }
        self.services.generate.side_effect = [
            self.offers,
            self.jobs,
            self.prompts,
            {"items": []},
            labels,
        ]
        save = cloud._CloudAudit.save

        def crash_after_response(audit, **fields):
            save(audit, **fields)
            if fields.get("cloud_outputs"):
                raise Crash()

        with patch.object(cloud._CloudAudit, "save", crash_after_response):
            for stage in ("3", "4", "5", "8", "11-14"):
                with self.assertRaises(Crash):
                    self.tick()
                self.restart()
                self.assertEqual(self.store.get(self.uid)["stage"], stage)
        row = self.tick()
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["report"], final)
        self.assertEqual(row["competitor_candidates"], {"items": []})
        self.assertEqual(self.services.generate.call_count, 5)
        self.services.generate.check_allowance.assert_called_once_with(required=5)
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(len(self.retrieved), 12)
        self.assertEqual(self.store.usage(), {**cloud.COST, "pages": 1})

    def test_changed_instructions_do_not_reuse_or_repeat_a_previous_result(self):
        def first(page, generate):
            generate("first", page)
            raise Crash()

        self.plan.side_effect = first
        self.services = replace(self.services, generate=Mock(return_value=self.offers))
        with self.assertRaises(Crash):
            self.tick()
        self.restart()
        self.plan.side_effect = lambda page, generate: generate("replacement", page)
        self.assertEqual(self.tick()["error_code"], "analysis_input_changed")
        self.services.generate.assert_called_once()
        self.assertEqual(self.posts + self.reads, [])

    def test_stale_worker_cannot_reserve_or_dispatch(self):
        stale = self.store.claim_cloud(self.uid, self.now)
        current = self.store.claim_cloud(self.uid, self.now)
        self.assertGreater(current["cloud_fence"], stale["cloud_fence"])
        audit = cloud._CloudAudit(self.store, self.services, stale)
        with self.assertRaises(Stopped):
            audit.reserve("analysis")
        with self.assertRaises(Stopped):
            audit.save(stage="6")
        self.assertEqual(self.store.usage(), {})
        self.assertEqual(self.tick()["status"], "done")

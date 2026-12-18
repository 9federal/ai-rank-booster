"""Simulate provider boundaries and ambiguous outcomes, with the real persistent queue."""

import time
from unittest.mock import patch

from infrastructure.ai_queries import ProviderPaused, normalize_answer
from infrastructure.api import sample
from infrastructure.api.runner import Services
from infrastructure.api.test_workflow import LIMITS, ApiCase
from infrastructure.integrations import olostep
from infrastructure.integrations.test_olostep import (
    FREE,
    GPT,
    PROMPTS,
    info,
    retrieve,
    rows,
)


class BatchTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.setup_app(
            Services(
                fetch=sample.fetch,
                olostep_key="offline",
                olostep_until=int(time.time()) + 600,
                limits=LIMITS.copy(),
            )
        )
        self.prepare_manual()
        self.path_batch = self.path + "/batches/chatgpt_search/1/"
        # Fail before any accidental requests can leave the test process.
        transport = patch.object(
            olostep, "_request", side_effect=AssertionError("network")
        )
        transport.start()
        self.addCleanup(transport.stop)

    def send(self):
        return self.post(self.path_batch + "submit", {"credits": 5})

    def test_require_exact_credits_and_block_duplicate_dispatch(self):
        self.assertEqual(self.post(self.path_batch + "estimate").json["credits"], 5)
        self.assertEqual(
            self.post(self.path_batch + "submit", {"credits": 4}).status_code, 422
        )
        self.assertEqual(
            self.post(self.path + "/batches/grok/1/submit", {"credits": 5}).status_code,
            404,
        )
        with patch.object(olostep, "submit", return_value="b1") as submit:
            self.assertEqual(self.send().status_code, 202)
            self.assertEqual(self.send().status_code, 409)
            row = self.tick()
            self.assertEqual(row["batches"]["chatgpt_search:1"]["id"], "b1")
            self.assertEqual(self.db.usage()["olostep"], 5)
            self.assertEqual(self.send().status_code, 409)
            self.assertEqual(submit.call_count, 1)
            items = submit.call_args.args[2]
            self.assertEqual(items, [(row["attempts"][0], sample.QUESTION)])
            self.assertEqual(
                self.post(
                    self.path + "/answers/a1", {"status": "ok", "text": "overlap"}
                ).status_code,
                409,
            )

    def test_preflight_block_keeps_manual_input_available(self):
        self.send()
        with patch.object(
            olostep,
            "submit",
            side_effect=olostep.SubmissionBlocked("billing_unverified"),
        ):
            row = self.tick()
        self.assertEqual(row["error_code"], "awaiting_answers")
        self.assertEqual(row["batch_error"], "billing_unverified")
        self.assertNotIn("olostep", self.db.usage())
        self.assertEqual(row.get("batches"), {})
        self.assertEqual(
            self.post(
                self.path + "/answers/a1", {"status": "ok", "text": "manual"}
            ).status_code,
            200,
        )
        self.assertEqual(self.send().status_code, 409)

    def test_unknown_post_is_not_replayed_after_restart(self):
        self.send()
        with patch.object(
            olostep, "submit", side_effect=ProviderPaused("timeout")
        ) as submit:
            row = self.tick()
            self.assertEqual(row["error_code"], "submission_unknown")
            self.assertEqual(row["batches"]["chatgpt_search:1"]["state"], "unknown")
            self.assertEqual(self.send().status_code, 409)
            self.db.recover()
            self.assertFalse(self.worker.run_once())
            submit.assert_called_once()

    def test_quota_blocks_submission_without_preflight(self):
        self.worker.services.limits["olostep"] = 4
        self.send()
        with patch.object(olostep, "submit") as submit:
            row = self.tick()
            submit.assert_not_called()
        self.assertNotIn("olostep", self.db.usage())
        self.assertEqual(row["batch_error"], "quota_olostep")
        self.assertEqual(row["error_code"], "awaiting_answers")

    def test_returning_receipt_survives_operator_stop(self):
        def stop_in_flight(*args, before_request):
            before_request()
            self.db.stop(self.uid)
            with self.assertRaises(ProviderPaused):
                before_request()
            return "receipt"

        self.send()
        with patch.object(olostep, "submit", side_effect=stop_in_flight):
            row = self.tick()
        self.assertEqual(row["error_code"], "operator_stop")
        self.assertIsNone(row["batch_job"])
        self.assertEqual(row["batches"]["chatgpt_search:1"]["id"], "receipt")
        self.assertEqual(self.send().status_code, 409)

    def test_after_expiry_only_read_only_collection(self):
        self.send()
        with patch.object(olostep, "submit", return_value="b1"):
            self.tick()

        def collect(_key, _provider, _id, items, *, on_answer, before_request):
            before_request()
            a = normalize_answer(items[0][0], {"status": "ok", "text": "original"})
            on_answer(a)
            return [a]

        with patch(
            "infrastructure.api.runner.time.time", return_value=time.time() + 2000
        ):
            self.assertEqual(self.send().status_code, 403)
            self.assertEqual(self.post(self.path_batch + "collect").status_code, 202)
            with patch.object(olostep, "collect", return_value=None):
                self.assertEqual(self.tick()["answers"], [])
            self.post(self.path_batch + "collect")
            with patch.object(olostep, "collect", side_effect=collect):
                row = self.tick()
        self.assertEqual(self.db.usage()["olostep"], 5)
        self.assertEqual(row["answers"][0]["origin"], "olostep")
        self.assertEqual(row["answers"][0]["text"], "original")
        self.assertEqual(self.post(self.path_batch + "collect").status_code, 409)

    def test_turning_off_all_external_calls_between_enqueue_and_claim(self):
        self.send()
        self.post("/api/live/stop")
        with patch.object(olostep, "submit") as submit:
            self.assertFalse(self.worker.run_once())
            row = self.row()
            submit.assert_not_called()
        self.assertEqual(row["error_code"], "interrupted")
        self.assertFalse(row["can_resume"])
        self.assertEqual(self.send().status_code, 409)
        self.assertNotIn("olostep", self.db.usage())


class BatchRecoveryTest(ApiCase):
    def test_partial_timeout_reopens_same_receipt_and_only_downloads_missing_items(
        self,
    ):
        self.setup_app(
            Services(
                fetch=sample.fetch,
                olostep_key="offline",
                olostep_until=int(time.time()) + 600,
                limits=LIMITS.copy(),
            )
        )
        self.start_audit("manual", config={"providers": [GPT], "repeats": 2})
        plan = sample.plan(None, None)
        plan["questions"] = [
            {"id": f"q{i}", "job_id": "j1", "type": "demo_time", "text": text}
            for i, text in enumerate(PROMPTS)
        ]
        self.supply("plan", plan)
        # A manual answer for another repeat belongs to the same audit.
        manual = {"status": "ok", "text": "Other repeat"}
        self.assertEqual(self.post(self.path + "/answers/a2", manual).status_code, 200)
        endpoint = self.path + "/batches/chatgpt_search/1/"
        page = rows()
        page["items"][0]["custom_id"] = "a3"
        exchanges = [
            FREE,
            {"id": "batch_1"},
            info(),
            page,
            retrieve(answer_markdown="First", web_searched=True),
            ProviderPaused("timeout"),
            info(),
            page,
            retrieve(answer_markdown="Second", web_searched=True),
        ]
        with patch.object(olostep, "_request", side_effect=exchanges) as transport:
            self.assertEqual(
                self.post(endpoint + "submit", {"credits": 10}).status_code, 202
            )
            self.tick()
            self.assertEqual(self.post(endpoint + "collect").status_code, 202)
            paused = self.tick()
            self.assertEqual(paused["batch_error"], "timeout")
            group = paused["batches"]["chatgpt_search:1"]
            self.assertEqual((group["id"], group["state"]), ("batch_1", "submitted"))
            self.assertEqual(paused["answers"][1]["text"], "First")
            self.assertEqual(
                self.post(endpoint + "submit", {"credits": 10}).status_code, 409
            )
            usage = self.db.usage()
            self.assertEqual(usage["olostep"], 10)

            self.setup_app(Services(olostep_key="offline"))
            self.assertTrue(self.login.json["olostep_read_only"])
            self.assertFalse(self.login.json["olostep_enabled"])
            self.assertEqual(self.post(endpoint + "collect").status_code, 202)
            with patch.object(
                self.db, "save_answer", wraps=self.db.save_answer
            ) as save:
                complete = self.tick()
            save.assert_called_once()
            self.assertEqual(save.call_args.args[1]["id"], "a3")
            self.assertEqual(complete["answers"][:2], paused["answers"])
            self.assertEqual(complete["answers"][2]["text"], "Second")
            self.assertEqual(
                complete["batches"]["chatgpt_search:1"]["state"], "received"
            )
            self.assertEqual(self.db.usage(), usage)
            self.assertEqual(self.post(endpoint + "collect").status_code, 409)
            self.assertEqual(
                [c.args[1] for c in transport.call_args_list[6:]],
                [
                    "/v1/batches/batch_1",
                    "/v1/batches/batch_1/items?status=completed",
                    "/v1/retrieve?retrieve_id=ret_1&formats=json",
                ],
            )
            self.assertEqual(sum(len(c.args) == 3 for c in transport.call_args_list), 1)

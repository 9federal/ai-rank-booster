"""Exercise the API, worker, Grok adapter and persistence with synthetic HTTPS."""

import io
import json
import os
import time
import unittest
from unittest.mock import patch

from infrastructure.api import sample
from infrastructure.api.runner import Services
from infrastructure.api.test_workflow import LIMITS, ORIGIN, ApiCase
from infrastructure.deployment.__main__ import configure
from infrastructure.integrations import grok

KEY = "synthetic-grok-test-credential"
MANUAL = {"status": "ok", "text": "Operator observation"}


def response(*, searched=True):
    text = sample.reply({"id": "a3"})(sample.QUESTION)["text"]
    inline = f"[[1]]({sample.URL})"
    message = {
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": [
            {
                "type": "output_text",
                "text": text + inline,
                "annotations": [
                    {
                        "type": "url_citation",
                        "url": sample.URL,
                        "title": "1",
                        "start_index": len(text),
                        "end_index": len(text + inline),
                    }
                ],
            }
        ],
    }
    search = {"type": "web_search_call", "status": "completed"}
    output = [search, message] if searched else [message]
    stream = io.BytesIO(json.dumps({"status": "completed", "output": output}).encode())
    stream.status = 200
    return stream


class GrokConfigTest(unittest.TestCase):
    def test_only_recent_verified_local_credit_can_enable_dispatch(self):
        opts = {
            "XAI_API_KEY": KEY,
            "GEOLAB_GROK_CALLS": "2",
            "GEOLAB_GROK_FREE_VERIFIED": "1",
            "GEOLAB_GROK_UNTIL": str(int(time.time()) + 600),
        }
        with patch.dict(os.environ, opts, clear=True):
            services = configure(local=True)
            self.assertTrue(services.grok_enabled())
            self.assertEqual(services.limits["grok"], 2)
            self.assertNotIn(KEY, repr(services))
            with self.assertRaises(ValueError):
                configure(local=False)
        for change in (
            {"XAI_API_KEY": ""},
            {"GEOLAB_GROK_FREE_VERIFIED": "0"},
            {"GEOLAB_GROK_CALLS": "121"},
            {"GEOLAB_GROK_UNTIL": "0"},
            {"GEOLAB_GROK_UNTIL": str(int(time.time()) + 7300)},
        ):
            with (
                patch.dict(os.environ, opts | change, clear=True),
                self.assertRaises(ValueError),
            ):
                configure(local=True)
        with patch.dict(os.environ, {"XAI_API_KEY": KEY}, clear=True):
            self.assertFalse(configure(local=True).grok_enabled())


class GrokDispatchTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.expiry = int(time.time()) + 600
        self.services = Services(
            fetch=sample.fetch,
            grok_key=KEY,
            grok_until=self.expiry,
            limits={**LIMITS, "grok": 2},
        )
        self.setup_app(self.services)
        self.tls = self.enterContext(patch.object(grok.ssl, "create_default_context"))
        connect = self.enterContext(patch.object(grok.http.client, "HTTPSConnection"))
        self.http = connect.return_value
        self.http.getresponse.return_value = response()
        self.survey = self.prepare_manual()

    def queue(self, slot="a3"):
        result = self.post(self.path + "/grok/" + slot)
        self.assertEqual(result.status_code, 202, result.data)

    def assert_locked(self):
        self.assertFalse(self.row()["can_resume"])
        self.assertEqual(self.post(self.path + "/resume").status_code, 409)
        self.assertEqual(self.post(self.path + "/answers/a3", MANUAL).status_code, 409)
        self.assertEqual(self.post(self.path + "/grok/a3").status_code, 409)
        self.assertEqual(self.db.usage()["grok"], 1)
        self.assertFalse(self.worker.run_once())
        self.http.request.assert_called_once()

    def test_authentication_no_question_override_and_duplicate_prevention(self):
        self.assertTrue(self.login.json["grok_enabled"])
        self.assertNotIn(KEY, self.login.get_data(as_text=True))
        target = self.path + "/grok/a3"
        anonymous = self.app.test_client().post(
            target, base_url=ORIGIN, headers={"Origin": ORIGIN}, json={}
        )
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(self.post(target, **{"X-CSRF-Token": ""}).status_code, 403)
        self.assertEqual(self.post(target, {"question": "Override"}).status_code, 400)
        self.assertEqual(self.post(self.path + "/grok/a1").status_code, 404)
        self.assertEqual(self.post(self.path + "/grok/missing").status_code, 404)
        self.queue()
        self.assertEqual(self.post(target).status_code, 409)
        self.assertEqual(self.post(self.path + "/answers/a3", MANUAL).status_code, 409)
        self.http.request.assert_not_called()
        row = self.tick()
        self.assertEqual(row["error_code"], "awaiting_answers")
        self.assertEqual(self.post(target).status_code, 409)
        self.assertEqual(self.post(self.path + "/answers/a3", MANUAL).status_code, 409)
        self.http.request.assert_called_once()
        payload = json.loads(self.http.request.call_args.kwargs["body"])
        self.assertEqual(
            payload["input"], [{"role": "user", "content": sample.QUESTION}]
        )
        self.assertNotIn(KEY, json.dumps(row))
        self.assertEqual(self.db.usage()["grok"], 1)

    def test_manual_capture_cannot_forge_origin_or_trigger_a_second_request(self):
        manual = self.path + "/answers/a3"
        self.assertEqual(
            self.post(manual, MANUAL | {"origin": "grok_api"}).status_code, 400
        )
        self.assertEqual(self.post(manual, MANUAL).status_code, 200)
        self.assertEqual(self.post(self.path + "/grok/a3").status_code, 409)
        self.assertEqual(self.row()["attempt_log"][2]["origin"], "manual")
        self.assertNotIn("grok", self.db.usage())
        self.http.request.assert_not_called()

    def test_interrupted_queue_drops_pending_command_on_manual_resume(self):
        self.queue()
        self.assertEqual(self.db.freeze_pending(), 1)
        self.assertEqual(self.post(self.path + "/resume").status_code, 202)
        row = self.tick()
        self.assertEqual(row["error_code"], "awaiting_answers")
        self.assertIsNone(row["grok_job"])
        self.assertNotIn("grok", self.db.usage())
        self.http.request.assert_not_called()

    def test_preflight_releases_only_the_unsent_request(self):
        self.queue()
        self.tick()
        self.queue("a4")
        self.tls.side_effect = lambda **_: self.services.halted.set()
        row = self.tick()
        self.assertEqual(row["error_code"], "awaiting_answers")
        self.assertEqual(row["grok_error"], "grok_disabled")
        self.assertEqual(set(row["grok_dispatches"]), {"a3"})
        self.assertEqual(self.db.usage(), {"survey": 6, "pages": 1, "grok": 1})
        self.http.request.assert_called_once()
        self.assertEqual(self.post(self.path + "/answers/a4", MANUAL).status_code, 200)

    def test_expiry_between_queue_and_worker_never_reserves(self):
        self.queue()
        with patch.object(time, "time", return_value=self.expiry):
            row = self.tick()
            self.assertEqual(self.post(self.path + "/grok/a3").status_code, 403)
        self.assertEqual(row["grok_error"], "grok_disabled")
        self.assertNotIn("grok", self.db.usage())
        self.http.request.assert_not_called()

    def test_timeout_remains_locked_after_stop_and_restart(self):
        self.queue()
        self.http.getresponse.side_effect = TimeoutError(KEY)
        row = self.tick()
        self.assertEqual(row["error_code"], "submission_unknown")
        self.assertEqual(row["grok_error"], "timeout")
        self.assertEqual(row["attempt_log"][2]["dispatch"], "unknown")
        self.assertNotIn(KEY, json.dumps(row))
        self.assert_locked()
        self.assertEqual(self.post(self.path + "/stop").status_code, 200)
        self.db.recover()
        self.setup_app(self.services)
        self.assert_locked()

    def test_malformed_provider_data_preserves_reservation_without_exposing_body(self):
        stream = io.BytesIO(KEY.encode())
        stream.status = 200
        self.http.getresponse.return_value = stream
        self.queue()
        row = self.tick()
        self.assertEqual(row["grok_error"], "invalid_response")
        self.assertEqual(row["answers"], [])
        self.assertNotIn(KEY, json.dumps(row))
        self.assert_locked()

    def test_lost_database_receipt_is_not_replayed_on_recovery(self):
        self.queue()
        with (
            patch.object(self.db, "finish_grok", side_effect=ConnectionError),
            self.assertRaises(ConnectionError),
        ):
            self.worker.run_once()
        self.assertEqual(self.row()["attempt_log"][2]["dispatch"], "dispatching")
        self.assertFalse(self.worker.run_once())
        row = self.row()
        self.assertEqual(row["error_code"], "interrupted")
        self.assertEqual(row["attempt_log"][2]["dispatch"], "unknown")
        self.assert_locked()

    def test_stop_during_response_saves_answer_and_resume_never_replays(self):
        def finish_after_stop():
            self.post(self.path + "/stop")
            return response()

        self.http.getresponse.side_effect = finish_after_stop
        self.queue()
        row = self.tick()
        self.assertEqual(row["error_code"], "operator_stop")
        self.assertEqual(row["attempt_log"][2]["dispatch"], "received")
        self.assertTrue(row["can_resume"])
        self.assertEqual(self.post(self.path + "/resume").status_code, 202)
        resumed = self.tick()
        self.assertEqual(resumed["answers"], row["answers"])
        self.assertEqual(resumed["error_code"], "awaiting_answers")
        self.http.request.assert_called_once()

    def test_two_queued_audits_compete_for_one_remaining_call(self):
        self.services.limits["grok"] = 1
        first, first_path = self.uid, self.path
        row = self.start_audit("manual", key="second")
        self.supply("plan", sample.plan(row["page"], None))
        self.assertEqual(self.post(first_path + "/grok/a3").status_code, 202)
        self.queue()
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.db.get(first)["answers"][0]["id"], "a3")
        row = self.tick()
        self.assertEqual(row["grok_error"], "quota_grok")
        self.assertFalse(row.get("grok_dispatches"))
        self.assertEqual(self.post(self.path + "/grok/a3").json["error"], "quota_grok")
        self.assertEqual(self.db.usage()["grok"], 1)
        self.http.request.assert_called_once()

    def test_provenance_survives_handoff_export_publication_and_import(self):
        self.http.getresponse.side_effect = [response(), response(searched=False)]
        for slot in ("a3", "a4"):
            self.queue(slot)
            self.tick()
        row = self.submit_all(
            [a for a in self.survey["attempts"] if a["provider"] != "grok"]
        )
        self.assertEqual(row["error_code"], "awaiting_competitors")
        self.assertEqual(row["attempt_log"][2]["origin"], "grok_api")
        self.assertEqual(row["grok_dispatches"]["a3"]["model"], grok.MODEL)
        handoff = self.client.get(
            self.path + "/handoff", base_url=ORIGIN, headers=self.headers
        )
        answers = {a["id"]: a for a in handoff.json["answers"]}
        self.assertEqual(answers["a3"]["origin"], "grok_api")
        self.assertEqual(answers["a3"]["sources"][0]["url"], sample.URL)
        self.assertEqual(answers["a4"]["error_code"], "search_unconfirmed")
        self.supply("competitors", sample.competitors(None, None, None))
        row = self.supply("report", sample.report(None, None, None, None, None))
        selected = {"answer_ids": ["a3"]}
        html = self.post(self.path + "/export", selected).json["html"]
        self.assertIn("Via Grok API", html)
        self.assertNotIn("Source reported in the import", html)
        self.assertNotIn(KEY, html)
        failed = self.post(self.path + "/export", {"answer_ids": ["a4"]}).json["html"]
        imported = self.post(
            "/api/import", {"audit": row}, **{"Idempotency-Key": "transfer"}
        )
        self.assertEqual(imported.status_code, 200, imported.data)
        self.path = "/api/audits/" + imported.json["audit_id"]
        replica = self.row()
        self.assertNotIn("grok_dispatches", replica)
        self.assertEqual(replica["attempt_log"][2]["dispatch"], "imported")
        shared = self.post(self.path + "/publish", selected)
        page = self.app.test_client().get(shared.json["url"], base_url=ORIGIN)
        self.assertIn("Via Grok API", page.get_data(as_text=True))
        self.assertIn("Source reported in the import", page.get_data(as_text=True))
        self.assertEqual(self.db.usage()["grok"], 2)
        self.assertEqual(self.http.request.call_count, 2)
        self.assertNotIn("Via Grok API · Web search", failed)

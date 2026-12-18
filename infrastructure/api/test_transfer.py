"""Move finished runs between deployments without any provider configuration."""

from copy import deepcopy
from unittest.mock import Mock, patch

from infrastructure.api import sample
from infrastructure.api.check_contract import example, validate_audit
from infrastructure.api.runner import Services
from infrastructure.api.test_workflow import LOCAL, ApiCase
from infrastructure.api.web import MAX_IMPORT
from infrastructure.integrations import olostep


class TransferTest(ApiCase):
    def setUp(self):
        super().setUp()
        self.setup_app(Services(), "https://demo.example")
        self.payload = example()
        self.key = {"Idempotency-Key": "transfer"}

    def send(self):
        return self.post("/api/import", {"audit": self.payload}, **self.key)

    def test_import_never_queues_or_replays_and_cannot_overwrite(self):
        self.payload.update(
            batch_job={"operation": "submit"},
            secret="private",
            stage="6",
            batches={"private": {}},
            manual_steps=True,
            created_at=1,
        )
        with patch.object(olostep, "submit") as submit:
            response = self.send()
            self.assertEqual(response.status_code, 200, response.data)
            uid = response.json["audit_id"]
            self.assertNotEqual(uid, self.payload["audit_id"])
            self.assertEqual(self.send().json["audit_id"], uid)
            self.assertEqual(len(self.db.recent()), 1)
            row = self.db.get(uid)
            self.assertEqual(row["stage"], "14")
            self.assertEqual(row["imported_from"], self.payload["audit_id"])
            self.assertEqual(row["answers"], self.payload["answers"])
            self.assertFalse(
                {"batch_job", "batches", "secret", "manual_steps"} & row.keys()
            )
            validate_audit(row)
            self.assertFalse(self.worker.run_once())
            submit.assert_not_called()
            self.assertEqual(self.db.usage(), {})
        self.payload["answers"][0]["text"] = "changed"
        self.assertEqual(self.send().status_code, 409)
        self.assertEqual(
            self.post("/api/start", {"url": sample.URL}, **self.key).status_code, 409
        )
        self.assertEqual(self.db.get(uid), row)

    def test_validation_auth_and_size(self):
        self.assertEqual(
            self.post("/api/import", {"audit": self.payload}).status_code, 400
        )
        self.assertEqual(
            self.post("/api/import", {}, **{"X-CSRF-Token": "wrong"}).status_code, 403
        )
        row = deepcopy(self.payload)
        for state in ("queued", "running", "paused", "failed", "done"):
            self.payload["status"] = state
            self.assertEqual(self.send().status_code, 422)
        self.payload = row
        self.payload["page"]["text"] = "x" * MAX_IMPORT
        self.assertEqual(self.send().status_code, 413)
        self.assertFalse(self.db.recent())
        self.payload["page"]["text"] = "x" * 550000
        self.assertEqual(self.send().status_code, 200)

    def test_export_and_revoke_every_link_for_one_audit(self):
        uid = self.send().json["audit_id"]
        url = LOCAL + uid
        selected = {"answer_ids": ["a2", "a3"]}
        res = self.post(url + "/export", selected)
        self.assertEqual(res.status_code, 200)
        html = res.json["html"]
        self.assertIn("Content-Security-Policy", html)
        self.assertIn("Импортированный замер", html)
        self.assertIn("<style>", html)
        self.assertNotIn("<script", html)
        self.assertIn(self.payload["answers"][1]["text"], html)
        self.assertNotIn(self.payload["answers"][0]["text"], html)
        self.assertNotIn(self.payload["audit_id"], html)
        urls = [self.post(url + "/publish", selected).json["url"] for _ in range(2)]
        another = self.start_audit(key="second")
        link = self.post(LOCAL + another["audit_id"] + "/publish", selected).json["url"]
        reader = self.app.test_client()
        self.assertEqual(self.post(url + "/unpublish").json["revoked"], 2)
        for path in urls:
            self.assertEqual(reader.get(path, base_url=self.origin).status_code, 404)
        self.assertEqual(reader.get(link, base_url=self.origin).status_code, 200)
        self.assertEqual(self.post(url + "/unpublish").json["revoked"], 0)
        self.assertEqual(self.post(url + "/export", selected).json["html"], html)

    def test_import_cannot_merge_two_brands_or_present_a_fixture_as_manual(self):
        rival = self.payload["competitors"][0]
        rival["name"] = "KURSRAUM"
        self.assertIn("ambiguous_brand", self.send().json["detail"])
        rival["name"] = "Abendwerk"
        self.payload["mode"] = "manual"
        self.assertIn("simulated_observation", self.send().json["detail"])
        self.assertFalse(self.db.recent())


class RecoveryTest(ApiCase):
    def test_manual_resume_does_not_repeat_stages_or_call_business(self):
        row = self.prepare_manual()
        self.assertEqual(
            self.post(
                self.path + "/answers/a1", {"status": "ok", "text": "first"}
            ).status_code,
            200,
        )
        self.post(self.path + "/stop")
        self.assertTrue(self.row()["can_resume"])
        usage = self.db.usage()
        forbidden = Mock(side_effect=AssertionError("unexpected call"))
        self.setup_app(
            Services(business=forbidden, fetch=forbidden, generate=forbidden)
        )
        self.assertEqual(self.post(self.path + "/resume").status_code, 202)
        self.assertEqual(self.post(self.path + "/resume").status_code, 409)
        current = self.tick()
        self.assertEqual(row["plan"], current["plan"])
        self.assertEqual(current["answers"][0]["text"], "first")
        self.assertEqual(current["error_code"], "awaiting_answers")
        current = self.submit_all(row["attempts"][1:])
        self.assertEqual(current["error_code"], "awaiting_competitors")
        self.assertEqual(self.db.usage(), usage)
        self.assertEqual(forbidden.mock_calls, [])

    def test_saved_report_survives_interruption_before_final_transition(self):
        payload = example()
        row = self.db.create("manual", sample.URL, payload["config"], "manual")
        self.uid = row["audit_id"]
        self.path = LOCAL + self.uid
        self.db.claim()
        for answer in payload["answers"]:
            self.db.save_answer(self.uid, answer)
        self.db.update(
            self.uid,
            stage="11-14",
            **{
                field: payload[field]
                for field in (
                    "plan",
                    "attempts",
                    "competitors",
                    "page",
                    "pages",
                    "report",
                )
            },
        )
        self.assertEqual(self.db.recover(), 1)
        self.assertEqual(self.post(self.path + "/resume").status_code, 202)
        complete = self.tick()
        self.assertEqual(complete["status"], "partial")
        self.assertEqual(complete["report"], payload["report"])
        self.assertEqual(self.db.usage(), {})

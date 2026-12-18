"""Verify durable prompt evidence using real transactions and offline adapters."""

import json
import time
from copy import deepcopy
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from infrastructure.ai_queries import ProviderPaused, build_attempts, normalize_answer
from infrastructure.answer_storage import Conflict, attempt_log
from infrastructure.api import sample
from infrastructure.api.check_contract import InvalidAudit, example, validate_audit
from infrastructure.api.runner import Services, batch_items
from infrastructure.api.test_workflow import LIMITS, LOCAL, ApiCase
from infrastructure.integrations import olostep
from infrastructure.report_storage_and_delivery import build_snapshot


class AttemptLogTest(ApiCase):
    def test_manual_capture_is_not_a_post_and_ids_are_local_to_a_run(self):
        first = self.prepare_manual()
        self.assertEqual({row["dispatch"] for row in attempt_log(first)}, {"planned"})
        url = self.path + "/answers/a1"
        answer = {"status": "ok", "text": "manually pasted result"}
        self.assertEqual(
            self.post(url, answer | {"question_text": "new"}).status_code, 400
        )
        for _ in range(2):
            self.assertEqual(self.post(url, answer).status_code, 200)
        captured = self.row()
        self.assertEqual(len(captured["answers"]), 1)
        log = attempt_log(captured)
        self.assertEqual(captured["attempt_log"], log)
        self.assertEqual(
            (log[0]["status"], log[0]["origin"], log[0]["dispatch"]),
            ("ok", "manual", "manual"),
        )
        self.assertEqual(log[0]["text"], sample.QUESTION)
        self.assertEqual(log[1]["dispatch"], "planned")
        second = attempt_log(self.start_audit(key="new-run"))
        self.assertEqual({r["dispatch"] for r in second}, {"fixture"})
        self.assertNotEqual(log[0]["run_id"], second[0]["run_id"])
        self.assertEqual(log[0]["prompt_id"], second[0]["prompt_id"])
        self.assertEqual(
            len(
                {
                    (r["run_id"], r["prompt_id"], r["model"], r["repeat"])
                    for r in log + second
                }
            ),
            12,
        )

    def test_freeze_and_check_actual_wire_text_before_acceptance_and_after_timeout(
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
        self.start_audit("manual")
        plan = sample.plan(None, None)
        original = "  Vienna  + £? & % # 東京\non Thursdays?  "
        plan["questions"][0]["text"] = original
        waiting = self.supply("plan", plan)
        waiting["plan"]["questions"][0]["text"] = "rewritten"
        self.assertEqual(batch_items(waiting, "chatgpt_search:1")[0][1], original)
        batch = self.path + "/batches/chatgpt_search/"
        posts = []

        def request(_key, _path, payload=None, *, before_request):
            before_request()
            if payload is None:
                return {
                    "active_subscription": {"id": "SUB_BASE"},
                    "allow_usage": True,
                    "credits": 100,
                }
            (item,) = payload["items"]
            query = parse_qs(urlsplit(item["url"]).query)["q"]
            entries = attempt_log(self.db.get(self.uid))
            entry = next(r for r in entries if r["id"] == item["custom_id"])
            self.assertEqual(
                (entry["text_source"], entry["dispatch"]), ("attempt", "dispatching")
            )
            self.assertEqual(query, [entry["text"]])
            posts.append(query[0])
            if len(posts) == 2:
                raise ProviderPaused("timeout")
            return {"id": "private-receipt"}

        with patch.object(olostep, "_request", side_effect=request):
            for repeat in (1, 2):
                self.assertEqual(
                    self.post(batch + f"{repeat}/submit", {"credits": 5}).status_code,
                    202,
                )
                self.tick()
        self.assertEqual(posts, [original, original])
        self.db.recover()
        self.assertFalse(self.worker.run_once())
        log = attempt_log(self.db.get(self.uid))
        self.assertEqual([r["status"] for r in log[:2]], ["submitted", "unknown"])
        self.assertEqual([r["text"] for r in log[:2]], posts)
        self.assertEqual({r["origin"] for r in log[:2]}, {"olostep"})
        self.assertNotIn("private-receipt", json.dumps(log))

    def test_interruption_without_receipt_is_unknown_but_collected_error_is_final(self):
        audit = self.prepare_manual()
        self.assertTrue(self.db.requeue(self.uid))
        self.db.claim()
        batch = {"state": "dispatching", "credits": 5}
        self.db.reserve(
            self.uid,
            "olostep",
            10,
            10,
            checkpoint={
                "batches": {"chatgpt_search:1": batch, "chatgpt_search:2": batch}
            },
        )
        self.db.record_batch_receipt(self.uid, "chatgpt_search:1", "receipt")
        failure = normalize_answer(
            audit["attempts"][0], {"status": "error", "error_code": "item_failed"}
        )
        self.db.save_answer(self.uid, failure | {"origin": "olostep"}, in_flight=True)
        self.assertEqual(self.db.recover(), 1)
        first, second = self.row()["attempt_log"][:2]
        self.assertEqual((first["dispatch"], first["status"]), ("received", "error"))
        self.assertEqual((second["dispatch"], second["status"]), ("unknown", "unknown"))
        self.assertFalse(self.db.resume_manual(self.uid))

    def test_a_reserved_slot_cannot_be_replaced_or_assigned_a_forged_source(self):
        row = self.prepare_manual()
        slot = row["attempts"][0]
        self.assertTrue(self.db.requeue(self.uid))
        self.db.claim()
        for key in ("plan", "attempts"):
            altered = deepcopy(row[key])
            if key == "plan":
                altered["questions"][0]["text"] = "renamed"
            else:
                altered[0]["question_text"] = "renamed"
            with self.assertRaises(Conflict):
                self.db.update(self.uid, **{key: altered})
        with self.assertRaises(ValueError):
            self.db.update(self.uid, attempt_log=[])
        answer = normalize_answer(slot, {"status": "ok", "text": "answer"}) | {
            "origin": "manual"
        }
        for change in (
            {"question_id": "other"},
            {"origin": "olostep"},
            {"id": "a2"},
            {"repeat": 2},
            {"question_text": "other"},
        ):
            with self.assertRaises(Conflict):
                self.db.save_answer(self.uid, answer | change)
        saved = self.db.get(self.uid)
        self.assertEqual(saved["answers"], [])
        self.assertEqual(saved["attempts"], row["attempts"])

    def test_import_never_trusts_the_private_log_and_manual_retries_are_idempotent(
        self,
    ):
        data = example() | {"mode": "manual"}
        for a in data["answers"]:
            a["origin"] = "manual"
        data["attempt_log"] = [{"id": "a1", "dispatch": "received", "text": "forged"}]
        data["batches"] = {"chatgpt_search:1": {"state": "received", "id": "fake"}}
        data["attempts"][0]["question_text"] = "forged"
        with self.assertRaisesRegex(InvalidAudit, "question_text_mismatch"):
            validate_audit(data)
        with self.assertRaisesRegex(ValueError, "question_text_mismatch"):
            self.db.import_audit("forged", data)
        data["attempts"][0]["question_text"] = sample.QUESTION
        for key in ("full", "legacy"):
            if key == "legacy":
                data.pop("attempts")
            result = self.post(
                "/api/import", {"audit": data}, **{"Idempotency-Key": key}
            )
            self.assertEqual(result.status_code, 200, result.data)
            uid = result.json["audit_id"]
            imported = self.db.get(uid)
            log = attempt_log(imported)
            self.assertEqual({row["dispatch"] for row in log}, {"imported"})
            self.assertEqual({row["text"] for row in log}, {sample.QUESTION})
            self.assertEqual({row["run_id"] for row in log}, {uid})
            answer = data["answers"][0].copy()
            answer.pop("origin")
            url = LOCAL + uid + "/answers/a1"
            self.assertEqual(self.post(url, answer).status_code, 200)
            self.assertEqual(
                self.post(url, answer | {"text": "changed"}).status_code, 409
            )
            self.assertEqual(self.db.get(uid), imported)
            self.assertFalse(self.worker.run_once())

    def test_pre_upgrade_import_is_still_idempotent(self):
        old = validate_audit(example())
        for a in old["attempts"]:
            del a["question_text"]
        imported = self.db.import_audit("before", old)
        current = validate_audit(old)
        self.assertEqual(self.db.import_audit("before", current), imported)
        self.assertEqual(attempt_log(imported)[0]["text_source"], "plan")

    def test_report_uses_frozen_text_and_only_selected_evidence(self):
        audit = example()
        audit["plan"]["questions"][0]["text"] = "rewritten"
        audit["attempt_log"] = [{"text": "forged"}]
        snapshot = build_snapshot(audit, ["a1"])
        self.assertEqual(snapshot["questions"], [{"id": "q1", "text": sample.QUESTION}])
        for private in (
            audit["audit_id"],
            "attempt_log",
            "rewritten",
            "forged",
            "run_id",
            "question_text",
        ):
            self.assertNotIn(private, json.dumps(snapshot))
        self.assertEqual(build_snapshot(audit, [])["questions"], [])
        audit["attempts"][1]["question_text"] = "different"
        with self.assertRaisesRegex(ValueError, "conflicting_question_text"):
            build_snapshot(audit, ["a1", "a2"])
        audit["answers"][0]["question_id"] = "q2"
        with self.assertRaisesRegex(ValueError, "attempt_mismatch"):
            build_snapshot(audit, ["a1"])

    def test_old_schedules_show_their_source_and_freeze_on_resume(self):
        row = self.start_audit("manual")
        plan = sample.plan(None, None)
        attempts = build_attempts(plan["questions"], **row["config"])
        self.assertTrue(
            self.db.requeue(
                self.uid, expected="awaiting_plan", plan=plan, attempts=attempts
            )
        )
        self.assertEqual(attempt_log(self.db.get(self.uid))[0]["text_source"], "plan")
        resumed = self.tick()
        self.assertEqual(resumed["attempts"][0]["question_text"], sample.QUESTION)
        self.assertEqual(attempt_log(resumed)[0]["text_source"], "attempt")

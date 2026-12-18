"""Run locally with unittest. GEOLAB_TEST_LOCAL_PG=1 selects disposable PostgreSQL schemas."""

import os
import secrets
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from infrastructure.database import Conflict, QuotaExceeded, Stopped, Store, can_resume

URL = "https://kursraum.example/workshop"
CONFIG = {"providers": ["chatgpt_search", "grok", "google_ai_overviews"], "repeats": 2}
ANSWER = {
    "id": "a1",
    "question_id": "q1",
    "provider": "chatgpt_search",
    "repeat": 1,
    "status": "ok",
    "text": "1. Abendwerk — class at 7 pm.\n2. Kursraum — evening group.",
    "sources": [{"url": "https://abendwerk.example/workshop", "title": "Abendwerk"}],
}


def completed():
    answers = [ANSWER | {"id": "a2", "repeat": 2}, ANSWER]
    return {
        "schema_version": 1,
        "audit_id": "original",
        "url": URL,
        "config": {"providers": ["chatgpt_search"], "repeats": 2},
        "mode": "fixture",
        "status": "done",
        "page": {"url": URL, "status": "ok", "text": "Kursraum"},
        "plan": {"questions": [{"id": "q1", "text": "When does the class start?"}]},
        "attempts": [
            {key: a[key] for key in ("id", "question_id", "provider", "repeat")}
            for a in answers
        ],
        "answers": answers,
        "competitors": [],
        "pages": [],
        "report": {"metrics": []},
    }


def race(stores, operation):
    barrier = threading.Barrier(len(stores))

    def run(db):
        barrier.wait(timeout=5)
        return operation(db)

    with ThreadPoolExecutor(len(stores)) as pool:
        return list(pool.map(run, stores))


class StoreTest(unittest.TestCase):
    def setUp(self):
        if os.environ.get("GEOLAB_TEST_LOCAL_PG") == "1":
            import psycopg
            from psycopg import sql

            admin = psycopg.connect("service=geolab", autocommit=True)
            self.addCleanup(admin.close)
            self.assertIsNone(admin.execute("SELECT inet_server_addr()").fetchone()[0])
            schema = "geolab_test_" + secrets.token_hex(10)
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            self.addCleanup(
                admin.execute,
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)),
            )
            self.dsn = f"service=geolab options='-csearch_path={schema}'"
        else:
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            self.dsn = str(Path(directory.name) / "audits.sqlite")
        self.db = self.connect()

    def connect(self):
        db = Store(self.dsn)
        self.addCleanup(db.close)
        return db

    def create(self, key="request"):
        return self.db.create(key, URL, CONFIG, "fixture")["audit_id"]

    def start(self):
        audit_id = self.create()
        row = self.db.claim()
        self.assertEqual((row["audit_id"], row["status"]), (audit_id, "running"))
        return audit_id

    def test_create_idempotent_by_all_inputs(self):
        self.assertIsNone(self.db.get("absent"))
        audit_id = self.start()
        self.assertEqual(
            self.db.create("request", URL, dict(reversed(CONFIG.items())), "fixture"),
            self.db.get(audit_id),
        )
        self.assertNotEqual(audit_id, self.create("Request"))
        for changes in ({"url": URL + "2"}, {"config": {}}, {"mode": "live"}):
            with self.assertRaises(Conflict):
                self.db.create(
                    "request",
                    **({"url": URL, "config": CONFIG, "mode": "fixture"} | changes),
                )
        self.assertEqual(2, len(self.db.recent()))

    def test_atomic_creation_and_single_fifo_claim(self):
        stores = [self.db, self.connect(), self.connect()]
        ids = race(
            stores, lambda s: s.create("same", URL, CONFIG, "fixture")["audit_id"]
        )
        self.assertEqual(1, len(set(ids)))
        second_id = self.create("another")
        claimed = race(stores, lambda s: s.claim())
        self.assertEqual([ids[0]], [a["audit_id"] for a in claimed if a])
        self.assertIsNone(self.db.claim())
        self.assertTrue(self.db.stop(ids[0]))
        self.assertEqual(self.db.claim()["audit_id"], second_id)

    def test_import_of_finished_audits_never_enters_worker_or_quota_ledger(self):
        for mode, status in (("fixture", "done"), ("manual", "partial")):
            source = completed() | {"mode": mode, "status": status}
            extra = {
                "created_at": 1,
                "updated_at": 1,
                "stage": "6",
                "batch_job": {"operation": "submit"},
                "batches": {"x": {"state": "unknown"}},
                "error_code": "interrupted",
                "imported_from": "forged",
                "unexpected": "private",
            }
            row = self.db.import_audit(mode, source | extra)
            self.assertNotEqual(row["audit_id"], source["audit_id"])
            self.assertGreater(row["created_at"], 1)
            self.assertGreater(row["updated_at"], 1)
            expected = source | {
                "audit_id": row["audit_id"],
                "imported_from": "original",
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "stage": "14",
            }
            self.assertEqual(row, expected)
            self.assertEqual(self.connect().get(row["audit_id"]), expected)
            self.assertNotIn("imported_from", self.db.recent(1)[0])
            self.assertFalse(self.db.requeue(row["audit_id"]))
        self.assertEqual(self.db.usage(), {})
        self.assertEqual(self.db.recover(), 0)
        self.assertIsNone(self.db.claim())

    def test_import_has_atomic_idempotency_shared_with_start(self):
        source = completed()
        rows = race([self.db, self.connect()], lambda db: db.import_audit("x", source))
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(len(self.db.recent()), 1)
        self.assertEqual(
            self.db.import_audit("x", dict(reversed(source.items()))), rows[0]
        )
        for patch_data in (
            {"audit_id": "another"},
            {"report": {"metrics": [1]}},
            {"answers": [ANSWER, ANSWER | {"id": "a2", "repeat": 2}]},
            {"answers": [source["answers"][0], ANSWER | {"text": "changed"}]},
        ):
            with self.assertRaises(Conflict):
                self.db.import_audit("x", source | patch_data)
        with self.assertRaises(Conflict):
            self.db.create("x", URL, source["config"], "fixture")
        self.db.create("X", URL, source["config"], "fixture")
        with self.assertRaises(Conflict):
            self.db.import_audit("X", source)

    def test_import_rejects_unfinished_and_rolls_back_even_after_first_answer(self):
        source = completed()
        for invalid in (
            {"status": "queued"},
            {"mode": "live"},
            {"schema_version": True},
            {"audit_id": ""},
            {"answers": [ANSWER, ANSWER | {"repeat": 0}]},
        ):
            with self.assertRaises(ValueError):
                self.db.import_audit("x", source | invalid)
        with self.assertRaises(Conflict):
            self.db.import_audit("x", source | {"answers": [ANSWER, ANSWER]})
        self.assertEqual(self.db.recent(), [])
        self.assertEqual(
            self.db.import_audit("x", source)["answers"], source["answers"]
        )

    def test_versioned_export_and_history(self):
        audit_id = self.start()
        self.db.update(
            audit_id, page={"text": "private text"}, plan={"questions": []}, stage="6"
        )
        self.db.update(audit_id, attempts=[{"id": "a1"}])
        self.db.save_answer(audit_id, ANSWER)
        self.db.update(audit_id, status="partial", stage="14", report={"metrics": []})
        saved = self.connect().get(audit_id)
        self.assertEqual(saved["schema_version"], 1)
        self.assertEqual(saved["status"], "partial")
        self.assertEqual(saved["page"]["text"], "private text")
        self.assertEqual(saved["answers"], [ANSWER])
        self.assertEqual(saved["attempts"], [{"id": "a1"}])
        self.assertEqual(saved["report"], {"metrics": []})
        self.assertEqual(
            self.db.recent(1),
            [
                {
                    k: saved[k]
                    for k in (
                        "audit_id",
                        "url",
                        "stage",
                        "status",
                        "mode",
                        "created_at",
                    )
                }
            ],
        )
        self.assertEqual(self.db.recent(0), [])
        with self.assertRaises(Stopped):
            self.db.update(audit_id, status="running")
        with self.assertRaises(Stopped):
            self.db.save_answer(audit_id, ANSWER)
        self.assertFalse(self.db.stop(audit_id))

    def test_immutable_identity_and_transaction_rollback(self):
        audit_id = self.start()
        for field in (
            "status",
            "answers",
            "config",
            "url",
            "mode",
            "schema_version",
            "imported_from",
            "created_at",
        ):
            with self.assertRaises(ValueError):
                self.db.update(audit_id, stage="8", **{field: "queued"})
        with self.assertRaises(ValueError):
            self.db.update(audit_id, plan={"bad": float("nan")})
        self.assertEqual(self.db.get(audit_id)["stage"], "1")
        self.assertEqual(self.db.get(audit_id)["answers"], [])

    def test_each_answer_is_append_only_per_id_and_slot(self):
        audit_id = self.start()
        race([self.db, self.connect()], lambda db: db.save_answer(audit_id, ANSWER))
        self.db.save_answer(audit_id, dict(reversed(ANSWER.items())))
        for change in (
            {"id": "a2"},
            {"text": "replaced"},
            {"repeat": 2},
            {"provider": "grok"},
        ):
            with self.assertRaises(Conflict):
                self.db.save_answer(audit_id, ANSWER | change)
        for change in (
            {"id": ""},
            {"audit_id": audit_id},
            {"repeat": 0},
            {"repeat": True},
        ):
            with self.assertRaises(ValueError):
                self.db.save_answer(audit_id, ANSWER | change)
        second = ANSWER | {
            "id": "a2",
            "repeat": 2,
            "text": None,
            "status": "error",
            "sources": [],
        }
        self.db.save_answer(audit_id, second)
        self.assertEqual(self.db.get(audit_id)["answers"], [ANSWER, second])

    def test_paused_handoff_must_match_expected_stage(self):
        audit_id = self.start()
        for field in ("plan", "competitors", "report"):
            code = "awaiting_" + field
            self.db.update(audit_id, status="paused", error_code=code)
            with self.assertRaises(Stopped):
                self.db.save_answer(audit_id, ANSWER)
            self.assertFalse(self.db.requeue(audit_id))
            self.assertTrue(
                self.db.requeue(audit_id, expected=code, **{field: ["test"]})
            )
            claimed = self.db.claim()
            self.assertEqual(claimed[field], ["test"])
            self.assertNotIn("error_code", claimed)
        self.db.update(audit_id, status="paused", error_code="awaiting_answers")
        self.db.save_answer(audit_id, ANSWER)
        job = {"operation": "collect", "provider": "chatgpt_search"}
        self.assertTrue(self.db.requeue(audit_id, batch_job=job))
        self.assertFalse(self.db.requeue(audit_id, batch_job=None))
        self.assertEqual(self.db.claim()["batch_job"], job)
        self.assertEqual(self.db.get(audit_id)["answers"], [ANSWER])

    def test_interruption_preserves_answers_and_quota_without_replay(self):
        audit_id = self.start()
        self.db.reserve(audit_id, "pages", 2, 2)
        self.db.save_answer(audit_id, ANSWER)
        self.db.close()
        db = self.connect()
        self.assertEqual(db.recover(), 1)
        self.assertEqual(db.recover(), 0)
        self.assertIsNone(db.claim())
        self.assertFalse(db.requeue(audit_id))
        self.assertFalse(db.requeue(audit_id, expected="interrupted"))
        row = db.get(audit_id)
        self.assertEqual((row["status"], row["error_code"]), ("paused", "interrupted"))
        self.assertEqual(row["answers"], [ANSWER])
        self.assertEqual(db.usage(), {"pages": 2})

    def test_freeze_pending_leaves_fixture_active_and_paused_rows_alone(self):
        active = self.db.create("active", URL, CONFIG, "manual")["audit_id"]
        self.db.claim()
        paused = self.db.create("paused", URL, CONFIG, "manual")["audit_id"]
        self.db.stop(paused)
        pending = [
            self.db.create(key, URL, CONFIG, "manual")["audit_id"]
            for key in ("first", "second")
        ]
        fixture = self.create("fixture")
        self.assertEqual(self.db.freeze_pending(), 2)
        self.assertEqual(self.db.freeze_pending(), 0)
        self.assertEqual(self.db.get(active)["status"], "running")
        self.assertEqual(self.db.get(paused)["error_code"], "operator_stop")
        for audit_id in pending:
            row = self.db.get(audit_id)
            self.assertEqual(
                (row["status"], row["error_code"]), ("paused", "interrupted")
            )
        self.assertEqual(self.db.recover(), 1)
        self.assertEqual(self.db.claim()["audit_id"], fixture)
        self.db.stop(fixture)
        self.assertIsNone(self.db.claim())

    def test_manual_resume_preserves_evidence_but_drops_unexecuted_job(self):
        audit_id = self.db.create("live", URL, CONFIG, "manual")["audit_id"]
        self.db.claim()
        self.db.reserve(audit_id, "survey", 4, 4)
        self.db.save_answer(audit_id, ANSWER)
        batches = {"chatgpt_search:1": {"state": "submitted", "id": "receipt"}}
        self.assertFalse(self.db.resume_manual("absent"))
        for code in (
            "interrupted",
            "operator_stop",
            "analysis_unavailable",
            "quota_analysis",
            "quota_pages",
            "quota_survey",
            "live_stopped",
            "fetch_disabled",
        ):
            self.db.update(
                audit_id,
                stage="7",
                attempts=[ANSWER],
                batches=batches,
                batch_job={"operation": "submit"},
                status="paused",
                error_code=code,
            )
            self.assertTrue(can_resume(self.db.get(audit_id)))
            self.assertTrue(self.db.resume_manual(audit_id))
            self.assertFalse(self.db.resume_manual(audit_id))
            row = self.db.claim()
            self.assertFalse(can_resume(row))
            self.assertIsNone(row["batch_job"])
            self.assertTrue(row["manual_steps"])
            self.assertNotIn("error_code", row)
            self.assertEqual(row["stage"], "7")
            self.assertEqual(row["batches"], batches)
            self.assertEqual(row["answers"], [ANSWER])
            self.assertEqual(row["attempts"], [ANSWER])
            self.assertEqual(self.db.usage(), {"survey": 4})

    def test_manual_resume_cannot_bypass_uncertain_batches_or_unrelated_pauses(self):
        for code, state in (
            ("interrupted", "dispatching"),
            ("operator_stop", "unknown"),
            ("awaiting_answers", "submitted"),
            ("submission_unknown", "received"),
        ):
            audit_id = self.create(code)
            self.db.claim()
            self.db.update(
                audit_id,
                status="paused",
                error_code=code,
                batches={"one": {"state": "received"}, "two": {"state": state}},
            )
            row = self.db.get(audit_id)
            self.assertFalse(can_resume(row))
            self.assertFalse(self.db.resume_manual(audit_id))
            self.assertEqual(self.db.get(audit_id), row)
            self.assertIsNone(self.db.claim())

    def test_worker_session_blocks_competitors_including_on_reconnect(self):
        self.db.acquire_worker_lock()
        self.db.acquire_worker_lock()
        if os.environ.get("GEOLAB_TEST_LOCAL_PG") != "1":
            # The deployment holds an OS file lock for SQLite.
            self.assertIsNone(self.db.claim())
            return
        other = self.connect()
        with self.assertRaises(RuntimeError):
            other.acquire_worker_lock()
        audit_id = self.start()
        # Simulate the connection being lost between commands, then another
        # worker replacing us during the outage. Old owner cannot claim/reserve.
        self.db._db._conn.close()
        other.acquire_worker_lock()
        self.assertEqual(other.recover(), 1)
        with self.assertRaises(RuntimeError):
            self.db.claim()
        with self.assertRaises(RuntimeError):
            self.db.reserve(audit_id, "analysis", 1, 1)
        self.assertEqual(other.usage(), {})
        other.close()
        self.assertIsNone(self.db.claim())
        self.assertEqual(self.db.get(audit_id)["error_code"], "interrupted")
        with self.assertRaises(RuntimeError):
            self.connect().acquire_worker_lock()

    def test_manual_completion_queues_in_the_same_commit(self):
        audit_id = self.start()
        second = ANSWER | {"id": "a2", "repeat": 2}
        attempts = [
            {key: a[key] for key in ("id", "question_id", "provider", "repeat")}
            for a in (ANSWER, second)
        ]
        self.db.update(
            audit_id, status="paused", error_code="awaiting_answers", attempts=attempts
        )
        self.assertFalse(
            self.db.save_answer(audit_id, ANSWER, requeue_when_complete=True)
        )
        self.assertIsNone(self.db.claim())
        self.assertTrue(
            self.db.save_answer(audit_id, second, requeue_when_complete=True)
        )
        self.db.close()
        audit = self.connect().claim()
        self.assertEqual(audit["answers"], [ANSWER, second])
        self.assertNotIn("error_code", audit)

    def test_stale_manual_answers_cannot_race_a_batch_or_change_the_plan(self):
        audit_id = self.start()
        with self.assertRaises(Conflict):
            self.db.save_answer(audit_id, ANSWER, requeue_when_complete=True)
        self.db.update(
            audit_id,
            status="paused",
            error_code="awaiting_answers",
            attempts=[ANSWER],
            batches={"chatgpt_search:1": {"state": "submitted"}},
        )
        for answer in (ANSWER, ANSWER | {"repeat": 2}):
            with self.assertRaises(Conflict):
                self.db.save_answer(audit_id, answer, requeue_when_complete=True)
        self.assertEqual(self.db.get(audit_id)["answers"], [])
        self.assertIsNone(self.db.claim())
        self.db.stop(audit_id)
        self.assertFalse(self.db.requeue(audit_id, expected="operator_stop"))

    def test_batch_receipt_preserved_when_operator_stops(self):
        audit_id = self.start()
        group = "chatgpt_search:1"
        self.db.update(
            audit_id,
            stage="6",
            batch_job={"operation": "submit"},
            batches={group: {"state": "dispatching", "credits": 24}},
        )
        self.db.stop(audit_id)
        self.db.record_batch_receipt(audit_id, group, "receipt-id")
        row = self.db.get(audit_id)
        self.assertIsNone(row["batch_job"])
        self.assertEqual(
            row["batches"][group],
            {"state": "submitted", "id": "receipt-id", "credits": 24},
        )
        self.assertEqual(
            (row["status"], row["error_code"]), ("paused", "operator_stop")
        )
        with self.assertRaises(Conflict):
            self.db.record_batch_receipt(audit_id, group, "other")
        with self.assertRaises(Stopped):
            self.db.record_batch_receipt("missing", group, "receipt-id")

    def test_cancel_preflight_releases_only_one_group_even_after_stop(self):
        group = "chatgpt_search:1"
        sending = {"state": "dispatching", "credits": 24}
        first = self.start()
        self.db.reserve(
            first, "olostep", 24, 100, checkpoint={"batches": {group: sending}}
        )
        self.db.record_batch_receipt(first, group, "first")
        self.db.stop(first)
        audit_id = self.create("second")
        self.db.claim()
        self.db.reserve(audit_id, "pages", 2, 2)
        other = {
            "chatgpt_search:2": {"state": "submitted", "credits": 8, "id": "second"}
        }
        self.db.reserve(audit_id, "olostep", 8, 100, checkpoint={"batches": other})
        self.db.reserve(
            audit_id,
            "olostep",
            24,
            100,
            checkpoint={
                "stage": "6",
                "batches": other | {group: sending},
                "batch_job": {"operation": "submit"},
            },
        )
        self.db.stop(audit_id)
        self.assertEqual(self.db.usage(), {"olostep": 56, "pages": 2})
        self.db.cancel_preflight(audit_id, group, "blocked")
        self.assertEqual(self.connect().usage(), {"olostep": 32, "pages": 2})
        row = self.db.get(audit_id)
        self.assertEqual(row["stage"], "6")
        self.assertEqual(row["status"], "paused")
        self.assertEqual(row["error_code"], "operator_stop")
        self.assertEqual(row["batches"], other)
        self.assertEqual(row["batch_error"], "blocked")
        self.assertIsNone(row["batch_job"])
        self.assertTrue(can_resume(row))
        for target in (group, "chatgpt_search:2"):
            with self.assertRaises(Conflict):
                self.db.cancel_preflight(audit_id, target, "again")
        self.assertEqual(self.db.get(audit_id), row)
        self.assertEqual(self.db.usage(), {"olostep": 32, "pages": 2})

    def test_cancel_preflight_requires_consistent_ledger_and_commits_atomically(self):
        audit_id = self.start()
        group = "chatgpt_search:1"
        sending = {"state": "dispatching", "credits": 24}
        self.db.update(audit_id, batches={group: sending})
        with self.assertRaises(Conflict):
            self.db.cancel_preflight(audit_id, group, "missing")
        self.db.reserve(audit_id, "olostep", 24, 24)
        for batches in (
            {group: sending | {"state": "unknown"}},
            {group: sending | {"id": "receipt"}},
            {group: sending | {"credits": True}},
            {group: sending | {"credits": 25}},
            {group: sending, "other": {"state": "submitted", "credits": 1}},
        ):
            self.db.update(audit_id, batches=batches)
            with self.assertRaises(Conflict):
                self.db.cancel_preflight(audit_id, group, "blocked")
            self.assertEqual(self.db.get(audit_id)["batches"], batches)
            self.assertEqual(self.db.usage(), {"olostep": 24})
        self.db.update(audit_id, batches={group: sending})
        with self.assertRaises(ValueError):
            self.db.cancel_preflight(audit_id, group, float("nan"))
        self.assertEqual(self.db.usage(), {"olostep": 24})
        self.db.cancel_preflight(audit_id, group, "blocked")
        self.assertEqual(self.db.usage(), {})
        self.assertEqual(self.db.get(audit_id)["status"], "running")
        self.db.update(audit_id, batches={group: sending})
        self.db.reserve(audit_id, "olostep", 24, 24)
        self.db.recover()
        with self.assertRaises(Stopped):
            self.db.cancel_preflight(audit_id, group, "interrupted")
        self.assertEqual(self.db.usage(), {"olostep": 24})

    def test_stop_blocks_writes_but_preserves_in_flight_response(self):
        audit_id = self.start()
        self.db.reserve(audit_id, "survey:grok", 1, 1)
        self.assertTrue(self.db.stop(audit_id))
        with self.assertRaises(Stopped):
            self.db.reserve(audit_id, "pages", 1, 5)
        with self.assertRaises(Stopped):
            self.db.update(audit_id, status="done")
        with self.assertRaises(Stopped):
            self.db.save_answer(audit_id, ANSWER)
        self.db.save_answer(audit_id, ANSWER, in_flight=True)
        self.assertEqual(self.db.get(audit_id)["answers"], [ANSWER])
        self.assertEqual(self.db.get(audit_id)["error_code"], "operator_stop")
        self.assertTrue(self.db.stop(self.create("queued")))
        self.assertIsNone(self.db.claim())

    def test_quota_is_atomic_and_global_to_the_store(self):
        audit_id = self.start()
        self.db.reserve(audit_id, "pages", 1, 3)
        self.db.reserve(audit_id, "pages", 2, 3)
        limits = {"pages": 3, "analysis": 2}
        with self.assertRaises(QuotaExceeded) as error:
            self.db.reserve_many(audit_id, {"analysis": 1, "pages": 1}, limits)
        self.assertEqual(error.exception.kind, "pages")
        with self.assertRaises(QuotaExceeded):
            self.db.reserve_many(audit_id, {"unknown": 1}, limits)
        for count in (True, 1.5, 0, -1):
            with self.assertRaises(ValueError):
                self.db.reserve(audit_id, "analysis", count, 3)
        self.assertEqual(self.db.usage(), {"pages": 3})
        self.db.stop(audit_id)
        self.create("next")
        other = self.db.claim()["audit_id"]
        with self.assertRaises(QuotaExceeded):
            self.db.reserve(other, "pages", 1, 3)

    def test_reservation_and_checkpoint_are_a_single_commit(self):
        audit_id = self.start()
        with self.assertRaises(ValueError):
            self.db.reserve(
                audit_id, "survey", 2, 2, checkpoint={"stage": "6", "bad": float("nan")}
            )
        self.assertEqual(self.db.usage(), {})
        self.assertEqual(self.db.get(audit_id)["stage"], "1")
        checkpoint = {"stage": "6", "attempts": [{"id": "a1"}, {"id": "a2"}]}
        self.db.reserve(audit_id, "survey", 2, 2, checkpoint=checkpoint)
        self.assertEqual(self.db.usage(), {"survey": 2})
        self.assertEqual(self.db.get(audit_id)["attempts"], checkpoint["attempts"])
        self.assertEqual(checkpoint["stage"], "6")
        with self.assertRaises(QuotaExceeded):
            self.db.reserve(audit_id, "survey", 1, 2, checkpoint={"stage": "7"})
        self.assertEqual(self.db.get(audit_id)["stage"], "6")

    def test_parallel_reservations_cannot_overspend(self):
        audit_id = self.start()

        def reserve(db):
            try:
                db.reserve(audit_id, "pages", 1, 1)
            except QuotaExceeded:
                return False
            return True

        self.assertEqual(
            sum(race([self.db, self.connect(), self.connect()], reserve)), 1
        )
        self.assertEqual(self.db.usage(), {"pages": 1})

    def test_independent_expiring_snapshot_copies(self):
        audit_id = self.start()
        with self.assertRaises(Conflict):
            self.db.publish(audit_id, {}, 30)
        self.db.update(audit_id, status="done", report={"private": "do not export"})
        with self.assertRaises(ValueError):
            self.db.publish(audit_id, {}, 0)
        with patch("infrastructure.database._now", return_value=100):
            public = {"title": "Test"}
            token = self.db.publish(audit_id, public, 30)
            revocable = self.db.publish(audit_id, public, 50)
            public["title"] = "modified"
            self.assertNotEqual(token, revocable)
            self.assertGreaterEqual(len(token), 22)
            self.assertIsNone(self.db.snapshot("absent"))
            self.assertTrue(self.db.revoke(revocable))
            self.assertFalse(self.db.revoke(revocable))
            self.assertIsNone(self.db.snapshot(revocable))
            self.assertEqual(self.db.snapshot(token), {"title": "Test"})
        with patch("infrastructure.database._now", return_value=130):
            self.assertIsNone(self.db.snapshot(token))

    def test_revoke_audit_removes_lost_links_only_for_the_chosen_report(self):
        first = self.start()
        self.db.update(first, status="partial")
        lost = [self.db.publish(first, {"first": i}, 3600) for i in range(2)]
        second = self.create("second")
        self.db.claim()
        self.db.update(second, status="done")
        kept = self.db.publish(second, {"second": True}, 3600)
        self.db.close()

        reopened = self.connect()
        self.assertEqual(reopened.revoke_audit(first), 2)
        self.assertEqual(reopened.revoke_audit(first), 0)
        self.assertEqual(reopened.revoke_audit("unknown"), 0)
        for token in lost:
            self.assertIsNone(reopened.snapshot(token))
        self.assertEqual(reopened.snapshot(kept), {"second": True})
        self.assertEqual(reopened.get(first)["status"], "partial")
        fresh = reopened.publish(first, {"new": True}, 3600)
        self.assertEqual(reopened.snapshot(fresh), {"new": True})

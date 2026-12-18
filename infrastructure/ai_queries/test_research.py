"""Offline checks for approved plans, resumable storage and operator controls."""

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from infrastructure.ai_queries import (
    ProviderPaused,
    build_attempts,
    normalize_answer,
    research,
)
from infrastructure.ai_queries import research_dispatch as dispatch
from infrastructure.ai_queries import research_store as store
from infrastructure.ai_queries.research_plan import batches, fixture, freeze, targets
from infrastructure.integrations import olostep


class Plans(unittest.TestCase):
    def test_sizes_and_v1_isolation(self):
        for mode in range(5, 15):
            plan = freeze(fixture(mode), mode)
            groups = list(batches(plan, "test"))
            self.assertEqual(len(plan["questions"]), 24 + (mode - 4) * 120)
            self.assertEqual(sum(g[-2] for g in groups), 960 + (mode - 4) * 4800)
            self.assertLessEqual(max(len(g[-1]) for g in groups), 96)
        for mode in (4, 15, False, 6.0):
            with self.assertRaises(ValueError):
                targets(mode)
        with self.assertRaises(ValueError):
            build_attempts(plan["questions"], ["chatgpt_search"], 2)
        with self.assertRaises(ValueError):
            build_attempts(plan["questions"][:6], ["perplexity"], 1)
        with self.assertRaises(ValueError):
            normalize_answer(
                {"provider": "gemini", "question_id": "q", "repeat": 1, "id": "a"},
                {"status": "ok", "text": "Test"},
            )

    def test_review_and_identity_checks(self):
        data = fixture(5)
        for field, value in (
            ("approved_blind", False),
            ("country", "at"),
            ("jobs", []),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                freeze(dict(data, **{field: value}), 5)
        rows = data["questions"]
        for field, value in (
            ("job_id", "unknown"),
            ("text", "Would PaperField work?"),
            ("text", "Try vendor.example?"),
            ("id", rows[0]["id"]),
            ("variant", "B"),
            ("text", rows[0]["text"]),
            ("type", "extra"),
        ):
            changed = rows[:4] + [{**rows[4], field: value}] + rows[5:]
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                freeze(dict(data, questions=changed), 5)

    def test_merge_and_reduce_without_inventing_variants(self):
        data = fixture(5)
        q = data["questions"][4]
        duplicate = dict(
            q, id="same", text="  " + q["text"].upper().replace(" ", "   ")
        )
        data["questions"].append(duplicate)
        data["questions"].pop(5)
        plan = freeze(data, 5)
        self.assertEqual(plan["counts"]["alternatives"], 23)
        self.assertEqual(plan["counts"]["duplicates"], 1)
        self.assertEqual(plan["questions"][4]["text"], q["text"])
        self.assertEqual(plan["questions"][4]["duplicates"], [duplicate])
        self.assertEqual(sum(g[-2] for g in batches(plan, "test")), 5720)


class ResearchDatabase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "research.sqlite"
        self.open_db()
        mock = patch.object(olostep, "_request")
        self.request = mock.start()
        self.addCleanup(mock.stop)

    def open_db(self):
        self.db = store.connect(self.path)
        self.addCleanup(self.db.close)

    def cli(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            research.main(["--db", str(self.path), *args])
        return json.loads(buf.getvalue())


class Simulation(ResearchDatabase):
    def test_full_simulation_resume_cli_and_export(self):
        result = self.cli("simulate", "demo", "--mode", "14", "--limit", "1")
        self.assertEqual(result["recorded"], 24)
        self.assertEqual(result["outcomes"]["unfinished"], 14664)
        self.cli("pause", "demo")
        with self.assertRaisesRegex(ValueError, "paused"):
            store.simulate(self.db, "demo")
        self.cli("resume", "demo")
        result = self.cli("simulate", "demo")
        self.assertEqual(result["source"], "simulation")
        self.assertEqual(result["recorded"], 14688)
        self.assertEqual(result["reconciled_credits"], 0)
        self.assertEqual(result["parts"], 153)
        self.assertEqual(result["batches"], 168)
        self.assertEqual(result["survey_credits"], 48960)
        self.assertEqual(result["allocation"], 60000)
        with self.assertRaisesRegex(ValueError, "simulation_only"):
            dispatch.submit(self.db, "demo", 1, "test", None)
        with self.assertRaisesRegex(ValueError, "simulation_only"):
            dispatch.collect(self.db, "demo", 1, "test")
        output = self.root / "private.json"
        self.cli("export", "demo", str(output))
        with self.assertRaises(FileExistsError):
            store.export(self.db, "demo", output)
        data = json.loads(output.read_text())
        self.assertEqual(data["source"], "simulation")
        answers = data["answers"]
        self.assertEqual(len({a["id"] for a in answers}), 14688)
        self.assertEqual(
            len({(a["audit_id"], a["local_answer_id"]) for a in answers}), 14688
        )
        self.assertEqual(
            len({(a["provider"], a["repeat"], a["question_id"]) for a in answers}),
            14688,
        )
        self.assertNotIn("receipt", data["progress"]["groups"][0])
        self.request.assert_not_called()


class Dispatch(ResearchDatabase):
    def setUp(self):
        super().setUp()
        self.now = 1_900_000_000
        self.expiry = self.now + 900_000
        clock = patch("time.time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.approval = dispatch.Approval(
            free_no_billing=True,
            countries_verified=True,
            verified_until=self.now + 3600,
            promo_expiry=self.expiry,
            deadline=self.now + 800_000,
            credit_cap=60000,
            other_commitments=0,
            other_outstanding=0,
            items_per_minute=20,
            retrievals_per_minute=60,
            analysis_seconds=1200,
        )
        self.credits = 1_000_000
        self.remote = {}
        self.request.side_effect = self.response
        self.timeout = False
        self.downloads = []
        store.create(self.db, "real", fixture(5), 5)

    def response(self, key, path, payload=None, **kwargs):
        if path == olostep._BALANCE:
            return {
                "allow_usage": True,
                "credits": self.credits + 500,
                "active_subscription": {"id": "SUB_BASE"},
                "breakdown": [
                    {
                        "allocated_units": 1000000,
                        "expiry_date": self.expiry,
                        "remaining_units": self.credits,
                    },
                    {"remaining_units": 500},
                ],
            }
        if payload:
            self.assertEqual(path, olostep._BATCHES)
            receipt = f"receipt_{len(self.remote) + 1}"
            self.remote[receipt] = payload
            price = 5 if "chatgpt" in payload["parser"]["id"] else 3
            self.credits -= price * len(payload["items"])
            if self.timeout:
                raise ProviderPaused("timeout")
            return {"id": receipt}
        if path.startswith("/v1/retrieve?"):
            self.downloads.append(path)
            if self.timeout and len(self.downloads) == 3:
                raise ProviderPaused("network_error")
            return {
                "json_content": json.dumps(
                    {
                        "answer_markdown": "Original",
                        "web_searched": True,
                        "private": "kept in the database",
                    }
                )
            }
        receipt = path.split("/")[3]
        group = self.remote[receipt]
        if "/items?" in path:
            items = [
                {**row, "retrieve_id": f"item_{i}"}
                for i, row in enumerate(group["items"])
            ]
            return {
                "batch_id": receipt,
                "status": "completed",
                "items": list(reversed(items)),
            }
        return {
            "id": receipt,
            "batch_parser": group["parser"]["id"],
            "status": "completed",
            "batch_country": "AT",
            "total_urls": len(group["items"]),
        }

    def submit(self, n=1, survey="real", **changes):
        approval = self.approval.model_copy(update=changes)
        return dispatch.submit(self.db, survey, n, "test", approval)

    def test_no_preflight_spend(self):
        for changes in (
            {"free_no_billing": False},
            {"countries_verified": False},
            {"verified_until": self.now},
            {"deadline": self.now + 20},
            {"other_outstanding": 1990},
            {"credit_cap": 0},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.submit(**changes)
        with self.assertRaisesRegex(ValueError, "wrong_batch"):
            self.submit(2)
        with self.assertRaisesRegex(ValueError, "not_a_simulation"):
            store.simulate(self.db, "real")
        with self.assertRaises(sqlite3.IntegrityError):
            store.create(self.db, "real", fixture(5), 5)
        self.request.assert_not_called()
        self.credits = 510_000
        with self.assertRaisesRegex(ValueError, "promotional_reserve"):
            self.submit(other_commitments=1)
        self.assertFalse(self.remote)
        self.assertEqual(store.batch(self.db, "real", 1)["state"], "ready")
        self.assertEqual(self.submit(), "receipt_1")

    def test_unknown_post_durable_recovery_validates_custom_ids(self):
        self.timeout = True
        with self.assertRaisesRegex(ProviderPaused, "timeout"):
            self.submit()
        self.db.close()
        self.open_db()
        self.assertEqual(store.status(self.db, "real")["state"], "receipt_required")
        self.cli("resume", "real")
        with self.assertRaisesRegex(ValueError, "already_dispatched"):
            self.submit()
        with self.assertRaisesRegex(ValueError, "receipt_required"):
            self.submit(2)
        self.timeout = False
        item = self.remote["receipt_1"]["items"][0]
        real_id = item["custom_id"]
        item["custom_id"] = "alien"
        with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
            dispatch.collect(self.db, "real", 1, "test", recover="receipt_1")
        self.assertEqual(store.batch(self.db, "real", 1)["state"], "uncertain")
        item["custom_id"] = real_id
        dispatch.collect(self.db, "real", 1, "test", recover="receipt_1")
        self.assertEqual(store.status(self.db, "real")["recorded"], 24)
        self.assertEqual(len(self.remote), 1)

    def test_inflight_intent_blocks_a_second_process(self):
        other = store.connect(self.path)
        self.addCleanup(other.close)

        def intercept(key, path, payload=None):
            if payload:
                with self.assertRaisesRegex(ValueError, "already_dispatched"):
                    dispatch.submit(other, "real", 1, "test", self.approval)
                with self.assertRaisesRegex(ValueError, "receipt_required"):
                    dispatch.submit(other, "real", 2, "test", self.approval)
            return self.response(key, path, payload)

        self.request.side_effect = intercept
        self.submit()
        self.assertEqual(len(self.remote), 1)

    def test_partial_download_skips_saved_rows_and_keeps_raw_local(self):
        self.submit()
        self.timeout = True
        with self.assertRaisesRegex(ProviderPaused, "network_error"):
            dispatch.collect(self.db, "real", 1, "test")
        self.assertEqual(store.status(self.db, "real")["recorded"], 2)
        self.timeout = False
        self.cli("pause", "real")
        dispatch.collect(self.db, "real", 1, "test")
        dispatch.collect(self.db, "real", 1, "test")
        self.assertEqual(len(self.downloads), 25)
        self.assertEqual(len(set(self.downloads)), 24)
        self.assertEqual(len(self.remote), 1)
        self.assertIn(
            "private", self.db.execute("SELECT raw FROM answers LIMIT 1").fetchone()[0]
        )
        path = self.root / "transfer.json"
        store.export(self.db, "real", path)
        self.assertNotIn("kept in the database", path.read_text())
        self.assertNotIn("receipt_1", path.read_text())
        with self.assertRaisesRegex(ValueError, "paused"):
            self.submit(2)

    def test_pacing_series_budget_and_billing_adjustments(self):
        store.create(self.db, "second", fixture(5), 5)
        self.credits = 519999
        self.submit()
        with self.assertRaisesRegex(ValueError, "throughput_limit"):
            self.submit(2)
        self.now += 72
        with self.assertRaisesRegex(ValueError, "promotional_reserve"):
            self.submit(1, "second")
        self.credits -= 8
        with self.assertRaisesRegex(ValueError, "reconcile_balance"):
            self.submit(2)
        with self.assertRaisesRegex(ValueError, "price_discrepancy"):
            dispatch.reconcile(self.db, "real", 1, "test", actual=128)
        dispatch.reconcile(self.db, "real", 1, "test", unrelated=8)
        self.assertEqual(store.status(self.db, "real")["reconciled_credits"], 120)
        self.submit(2)
        self.assertEqual(len(self.remote), 2)

    def test_wave_and_pilot_review_gates(self):
        for n in range(1, 13):
            if n == 7:
                with self.assertRaisesRegex(ValueError, "collect_wave"):
                    self.submit(n)
                for previous in range(1, 7):
                    dispatch.collect(self.db, "real", previous, "test")
            self.submit(n)
            self.now += 80
        for n in range(7, 13):
            dispatch.collect(self.db, "real", n, "test")
        with self.assertRaisesRegex(ValueError, "pilot_review_required"):
            self.submit(13)
        self.submit(13, pilot_only=False, pilot_reviewed=True)
        self.assertEqual(len(self.remote["receipt_13"]["items"]), 96)
        self.assertNotIn("PaperField", json.dumps(self.remote))

    def test_bounded_run_respects_checkpoints_and_is_idempotent(self):
        approval = self.approval

        def wait(seconds):
            self.now += seconds

        with patch("time.sleep", side_effect=wait):
            with self.assertRaisesRegex(ValueError, "review_boundary"):
                dispatch.run_range(self.db, "real", 1, 7, "test", approval)
            for first, last in ((1, 6), (1, 6), (7, 12), (13, 18), (19, 24), (25, 36)):
                approval = approval.model_copy(
                    update={
                        "verified_until": self.now + 7200,
                        "pilot_only": first < 13,
                        "pilot_reviewed": first >= 13,
                        "first_block_reviewed": first >= 19,
                    }
                )
                dispatch.run_range(self.db, "real", first, last, "test", approval)
                self.assertEqual(len(self.remote), last)
        progress = store.status(self.db, "real")
        self.assertEqual(progress["recorded"], 1728)
        self.assertEqual(progress["state"], "complete")
        self.assertEqual(progress["reconciled_credits"], 5760)
        self.assertEqual(len(self.downloads), 1728)
        self.assertEqual(len({r["parser"]["id"] for r in self.remote.values()}), 6)

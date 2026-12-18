"""Cross-stage acceptance tests. No provider, prompt or external page requests."""

import json
import os
import secrets
import sqlite3
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import psycopg
from psycopg import sql

from infrastructure.ai_queries import PROVIDERS, run_attempt
from infrastructure.api import sample
from infrastructure.api.contracts import validate_plan, validate_report
from infrastructure.api.runner import DEFAULT_CONFIG, Services, Worker
from infrastructure.api.web import create_app
from infrastructure.database import Store

ORIGIN = "http://127.0.0.1:8766"
LOCAL = "/api/audits/"
LIMITS = {"survey": 120, "pages": 25, "olostep": 12, "analysis": 2}


def local_store(case):
    if os.getenv("GEOLAB_TEST_LOCAL_PG") == "1":
        pg = psycopg.connect("service=geolab", autocommit=True)
        case.addCleanup(pg.close)
        case.assertIsNone(pg.execute("SELECT inet_server_addr()").fetchone()[0])
        schema = "audit_test_" + secrets.token_hex(8)
        pg.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        case.addCleanup(
            pg.execute, sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema))
        )
        dsn = f"service=geolab options='-csearch_path={schema}'"
    else:
        directory = tempfile.TemporaryDirectory()
        case.addCleanup(directory.cleanup)
        dsn = str(Path(directory.name) / "run.sqlite")
    store = Store(dsn)
    case.addCleanup(store.close)
    return store


class ApiCase(unittest.TestCase):
    def setUp(self):
        self.db = local_store(self)
        self.secret = secrets.token_urlsafe(32)
        self.setup_app(Services(fetch=sample.fetch))

    def setup_app(self, services, origin=ORIGIN):
        self.worker = Worker(self.db, services)
        self.app = create_app(self.db, self.worker, secret=self.secret, origin=origin)
        self.client = self.app.test_client()
        self.client.environ_base["HTTP_HOST"] = origin.split("://")[1]
        self.origin = origin
        self.headers = {"Origin": origin}
        login = self.post("/api/login", {"secret": self.secret})
        self.assertEqual(login.status_code, 200, login.data)
        self.headers["X-CSRF-Token"] = login.json["csrf"]
        if origin == ORIGIN:
            self.assertNotIn("Set-Cookie", login.headers)
            self.headers["Authorization"] = "Bearer " + login.json["token"]
        self.login = login

    def post(self, url, data=None, **extra):
        return self.client.post(
            url,
            json={} if data is None else data,
            headers={**self.headers, **extra},
            base_url=self.origin,
        )

    def start_audit(self, mode="fixture", key="test", config=None):
        data = {"url": sample.URL, "mode": mode}
        if config is not None:
            data["config"] = config
        response = self.post("/api/start", data, **{"Idempotency-Key": key})
        self.assertEqual(response.status_code, 202, response.data)
        self.uid = response.json["audit_id"]
        self.path = LOCAL + self.uid
        return self.tick()

    def tick(self):
        self.assertTrue(self.worker.run_once())
        return self.row()

    def row(self):
        res = self.client.get(self.path, base_url=self.origin, headers=self.headers)
        self.assertEqual(res.status_code, 200, res.data)
        return res.json

    def supply(self, step, data):
        res = self.post(f"{self.path}/inputs/{step}", {"data": data})
        self.assertEqual(res.status_code, 202, res.data)
        return self.tick()

    def prepare_manual(self):
        row = self.start_audit("manual")
        self.assertEqual(row["error_code"], "awaiting_plan")
        plan = sample.plan(row["page"], None)
        row = self.supply("plan", plan)
        self.assertEqual(row["error_code"], "awaiting_answers")
        return row

    def submit_all(self, attempts):
        for a in reversed(attempts):
            out = run_attempt(a, sample.QUESTION, sample.reply(a))
            result = self.post(self.path + "/answers/" + a["id"], out)
            self.assertIn(result.status_code, (200, 202), result.data)
        return self.tick()


class WorkflowTest(ApiCase):
    def test_synthetic_to_selected_read_only_snapshot(self):
        forbidden = Mock(side_effect=AssertionError("network must stay off"))
        self.setup_app(
            Services(fetch=forbidden, generate=forbidden, business=forbidden)
        )
        row = self.start_audit()
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["progress"], {"planned": 6, "completed": 6, "ok": 4})
        self.assertEqual(
            row["report"]["coverage"],
            {"planned": 6, "ok": 4, "error": 1, "no_overview": 1},
        )
        self.assertEqual(self.db.usage(), {})
        publish = self.path + "/publish"
        self.assertEqual(self.post(publish).status_code, 400)
        self.assertEqual(
            self.post(publish, {"answer_ids": ["unknown"]}).status_code, 422
        )
        self.assertEqual(
            self.post(publish, {"answer_ids": [], "ttl": 86401}).status_code, 400
        )
        res = self.post(publish, {"answer_ids": ["a2", "a3"], "ttl": 60})
        self.assertEqual(res.status_code, 201)
        reader = self.app.test_client()
        url = res.json["url"]
        report = reader.get(url, base_url=ORIGIN)
        self.assertEqual(report.status_code, 200)
        html = report.get_data(as_text=True)
        self.assertIn("50%", html)
        self.assertIn("75%", html)
        self.assertIn(row["report"]["actions"][0]["action"], html)
        self.assertNotIn(row["page"]["text"], html)
        self.assertNotIn(row["answers"][0]["text"], html)
        self.assertNotIn(self.uid, html)
        self.assertIn("script-src 'none'", report.headers["Content-Security-Policy"])
        self.assertEqual(report.headers["Cache-Control"], "no-store")
        self.assertEqual(reader.post(url, base_url=ORIGIN).status_code, 405)
        self.assertEqual(reader.get(self.path, base_url=ORIGIN).status_code, 401)
        self.assertEqual(
            self.post("/api/shares/" + res.json["share_id"] + "/revoke").status_code,
            200,
        )
        self.assertEqual(reader.get(url, base_url=ORIGIN).status_code, 404)
        self.assertEqual(self.db.usage(), {})
        forbidden.assert_not_called()

    def test_whole_manual_bridge_out_of_order_and_retry(self):
        row = self.prepare_manual()
        self.assertEqual(self.db.usage(), {"survey": 6, "pages": 1})
        self.assertEqual(
            self.post(self.path + "/publish", {"answer_ids": []}).status_code, 409
        )
        first = self.path + "/answers/a1"
        self.assertEqual(
            self.post(
                first, {"provider": "grok", "status": "ok", "text": "fake"}
            ).status_code,
            422,
        )
        self.assertEqual(
            self.post(
                first,
                {
                    "status": "ok",
                    "text": "ok",
                    "sources": [{"url": sample.URL, "cited": False}],
                },
            ).status_code,
            422,
        )
        after = self.submit_all(row["attempts"])
        self.assertEqual(after["error_code"], "awaiting_competitors")
        self.assertEqual(
            self.post(first, sample.reply({"id": "a1"})(sample.QUESTION)).status_code,
            200,
        )
        self.assertEqual(
            self.post(first, {"status": "ok", "text": "changed"}).status_code, 409
        )
        self.assertEqual(
            self.post(
                self.path + "/inputs/competitors",
                {
                    "data": [
                        {
                            "id": "c1",
                            "name": "outsider",
                            "url": None,
                            "answer_ids": ["a4"],
                        }
                    ]
                },
            ).status_code,
            422,
        )
        after = self.supply("competitors", sample.competitors(None, None, None))
        self.assertEqual(after["pages"][0]["competitor_id"], "c1")
        self.assertEqual(after["error_code"], "awaiting_report")
        report = sample.report(None, None, None, None, None)
        bad = deepcopy(report)
        bad["actions"][0]["answer_ids"] = ["missing"]
        self.assertEqual(
            self.post(self.path + "/inputs/report", {"data": bad}).status_code, 422
        )
        row = self.supply("report", report)
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["report"], report)
        self.assertEqual(self.db.usage(), {"survey": 6, "pages": 2})
        self.assertTrue(all(a["origin"] == "manual" for a in row["answers"]))

    def test_real_business_seam_cannot_mutate_original_inputs(self):
        def competitors(offer, answers, generate):
            offer["brand"] = "changed"
            answers[0]["text"] = "changed"
            answers.clear()
            return sample.competitors(None, None, None)

        def plan(page, generate):
            return generate("name", page)

        generate = Mock(return_value=sample.plan(None, None))
        report = Mock(side_effect=sample.report)
        business = SimpleNamespace(competitors=competitors, plan=plan, report=report)
        self.setup_app(
            Services(
                fetch=sample.fetch, generate=generate, business=business, limits=LIMITS
            )
        )
        audit = self.start_audit("manual")
        row = self.submit_all(audit["attempts"])
        self.assertEqual(row["status"], "partial")
        self.assertEqual(len(report.call_args.args[1]), 6)
        self.assertEqual(report.call_args.args[0]["offer"]["brand"], "Kursraum")
        self.assertNotIn("changed", json.dumps(row))
        self.assertEqual(self.db.usage()["analysis"], 1)

    def test_repair_a_broken_callback_without_rerunning_the_survey(self):
        report = Mock(return_value={"invalid": "private"})
        business = SimpleNamespace(
            plan=sample.plan, competitors=sample.competitors, report=report
        )
        self.setup_app(Services(fetch=sample.fetch, business=business))
        with self.assertLogs("infrastructure.api.runner", level="INFO") as logs:
            audit = self.start_audit("manual")
            failed = self.submit_all(audit["attempts"])
        self.assertEqual(failed["error_code"], "invalid_stage_data")
        self.assertTrue(failed["can_resume"])
        self.assertIn(self.uid, str(logs.output))
        for value in (sample.URL, sample.QUESTION, self.secret, "private"):
            self.assertNotIn(value, str(logs.output))
        usage = self.db.usage()
        self.assertEqual(self.post(self.path + "/resume").status_code, 202)
        self.assertEqual(self.tick()["error_code"], "awaiting_report")
        fixed = self.supply("report", sample.report(None, None, None, None, None))
        self.assertEqual(fixed["status"], "partial")
        self.assertEqual(failed["answers"], fixed["answers"])
        self.assertEqual(self.db.usage(), usage)
        report.assert_called_once()

    def test_matrix_of_six_questions_three_providers_two_repeats(self):
        plan = sample.plan(None, None)
        plan["questions"] = [
            {
                "id": f"q{n}",
                "job_id": "j1",
                "type": f"type{n}",
                "text": f"Buyer question {n}?",
            }
            for n in range(6)
        ]
        self.start_audit("manual")
        row = self.supply("plan", plan)
        self.assertEqual(row["progress"]["planned"], 36)
        self.assertEqual(
            len(
                {
                    (a["question_id"], a["provider"], a["repeat"])
                    for a in row["attempts"]
                }
            ),
            36,
        )
        self.assertEqual({a["provider"] for a in row["attempts"]}, set(PROVIDERS))
        self.assertEqual(self.db.usage()["survey"], 36)
        self.assertFalse(self.worker.run_once())

    def test_no_answers_fail_before_competitors(self):
        self.start_audit(
            "manual", config={"providers": ["google_ai_overviews"], "repeats": 1}
        )
        self.supply("plan", sample.plan(None, None))
        self.post(self.path + "/answers/a1", {"status": "no_overview"})
        row = self.tick()
        self.assertEqual(
            (row["status"], row["error_code"]), ("failed", "no_usable_answers")
        )
        self.assertNotIn("competitors", row)

    def test_fetch_failure_never_invokes_business(self):
        business = Mock()
        self.setup_app(
            Services(
                fetch=lambda _: {"status": "error", "text": None}, business=business
            )
        )
        row = self.start_audit("manual")
        self.assertEqual((row["status"], row["stage"]), ("failed", "2"))
        business.plan.assert_not_called()

    def test_db_failure_does_not_repeat_network_or_stall_queue(self):
        fetch = Mock(side_effect=sample.fetch)
        self.setup_app(Services(fetch=fetch))
        first = self.db.create("1", sample.URL, DEFAULT_CONFIG, "manual")
        second = self.db.create("2", sample.URL, DEFAULT_CONFIG, "fixture")
        update = self.db.update

        def write(uid, **fields):
            if "page" in fields:
                raise sqlite3.OperationalError("simulated outage")
            update(uid, **fields)

        with (
            patch.object(self.db, "update", side_effect=write),
            self.assertRaises(sqlite3.Error),
        ):
            self.worker.run_once()
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.db.get(first["audit_id"])["error_code"], "interrupted")
        self.assertEqual(self.db.get(second["audit_id"])["status"], "partial")
        fetch.assert_called_once()

    def test_quota_before_group_and_emergency_halt(self):
        self.setup_app(Services(fetch=sample.fetch, limits={**LIMITS, "survey": 5}))
        self.start_audit("manual")
        row = self.supply("plan", sample.plan(None, None))
        self.assertEqual(row["error_code"], "quota_survey")
        self.assertNotIn("survey", self.db.usage())
        self.assertNotIn("attempts", row)
        self.assertEqual(self.post("/api/live/stop").status_code, 200)
        r = self.post(
            "/api/start",
            {"url": sample.URL, "mode": "manual"},
            **{"Idempotency-Key": "again"},
        )
        self.assertEqual(r.status_code, 403)
        self.assertEqual(
            self.start_audit("fixture", key="still-offline")["status"], "partial"
        )

    def test_no_brand_leakage_and_report_validation(self):
        for name in ("Kursraum", "_Kursraum_", "__KURSRAUM__", "Ｋｕｒｓｒａｕｍ"):
            plan = sample.plan(None, None)
            plan["questions"][0]["text"] = "Try " + name + "?"
            with self.assertRaisesRegex(ValueError, "brand_in_question"):
                validate_plan(plan, sample.URL)
        row = self.start_audit()
        for bad in (
            {"coverage": {"ok": 6, "planned": 6, "error": 0, "no_overview": 0}},
            {"metrics": row["report"]["metrics"][:1]},
            {"comparison": []},
        ):
            with self.assertRaises(ValueError):
                validate_report({**row["report"], **bad}, row)


class AccessTest(ApiCase):
    def test_origin_csrf_login_logout_and_isolation(self):
        client = self.app.test_client()
        self.assertEqual(client.get("/api/audits", base_url=ORIGIN).status_code, 401)
        self.assertEqual(
            client.get("/api/session", base_url="http://arbitrary.example").status_code,
            400,
        )
        self.assertEqual(
            client.post(
                "/api/login", json={"secret": self.secret}, base_url=ORIGIN
            ).status_code,
            403,
        )
        self.assertEqual(
            self.post("/api/start", {}, Origin="http://127.0.0.1:9999").status_code, 403
        )
        self.assertEqual(
            self.post("/api/start", {}, **{"X-CSRF-Token": "bad"}).status_code, 403
        )
        self.assertEqual(self.post("/api/logout").status_code, 200)
        self.assertEqual(
            self.client.get(
                "/api/audits", base_url=ORIGIN, headers=self.headers
            ).status_code,
            401,
        )
        with self.assertRaises(ValueError):
            create_app(self.db, self.worker, secret=" " * 32, origin=ORIGIN)

    def test_https_cookie_has_required_flags_and_expires(self):
        self.setup_app(Services(), "https://demo.example")
        cookie = self.login.headers["Set-Cookie"]
        for flag in ("__Host-", "Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(flag, cookie)
        self.assertNotIn("token", self.login.json)
        self.assertEqual(self.post("/api/logout").status_code, 200)
        self.assertFalse(
            self.client.get("/api/session", base_url=self.origin).json["authenticated"]
        )

    def test_start_retries_and_malformed_requests(self):
        self.assertEqual(self.post("/api/start", {"url": sample.URL}).status_code, 400)
        row = self.start_audit()
        retry = self.post(
            "/api/start", {"url": sample.URL}, **{"Idempotency-Key": "test"}
        )
        self.assertEqual(retry.json["audit_id"], row["audit_id"])
        self.assertFalse(self.worker.run_once())
        conflict = self.post(
            "/api/start", {"url": sample.RIVAL}, **{"Idempotency-Key": "test"}
        )
        self.assertEqual(conflict.status_code, 409)
        for value in (
            "http://example.org",
            "https://127.0.0.1/",
            "file:///etc/hosts",
            22,
        ):
            response = self.post(
                "/api/start", {"url": value}, **{"Idempotency-Key": "invalid"}
            )
            self.assertEqual(response.status_code, 422)
        oversized = self.post(
            "/api/start", {"url": "a" * 530000}, **{"Idempotency-Key": "big"}
        )
        self.assertEqual(oversized.status_code, 413)

"""HTTPS judge sessions against the real worker, Team bridge and isolated SQL store."""

import secrets
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import business_logic
from infrastructure.ai_queries import ProviderPaused, normalize_answer
from infrastructure.ai_queries.cloud import (
    CONFIG,
    COST,
    CloudWorker,
    budget,
    live_config,
)
from infrastructure.database import Store
from infrastructure.database.judge import MAX_ACTIVE, MAX_RUNS, Judges
from infrastructure.integrations import olostep
from infrastructure.integrations.codex import AnalysisUnavailable

from . import sample
from .check_contract import validate_audit
from .judge import create_judge_app
from .runner import Services
from .team import Team
from .test_planning import fetch, outputs
from .test_workflow import local_store

HOST = "judge.example"
ORIGIN = "https://" + HOST
COOKIE = "__Host-geolab-judge"
AUDITS = "/judge/audits"
COMPLETED = "/internal/completed"
STOP = "/internal/stop"


class JudgeTest(unittest.TestCase):
    def setUp(self):
        self.store = local_store(self)
        self.store.acquire_worker_lock()
        self.secret = secrets.token_urlsafe(32)
        self.admin = {"Authorization": "Bearer " + self.secret}
        self.services = Services(
            cloud=True,
            business=Team(business_logic),
            fetch=Mock(
                side_effect=lambda url: (
                    fetch(url) if url == sample.URL else sample.fetch(url)
                )
            ),
            generate=Mock(side_effect=self.analysis),
            olostep_key="simulation",
            olostep_until=int(time.time()) + 3600,
            limits={k: v * MAX_RUNS for k, v in COST.items()},
        )
        self.submit = self.enterContext(
            patch.object(
                olostep,
                "submit",
                side_effect=lambda key, provider, items, **kwargs: (
                    "receipt-" + provider
                ),
            )
        )
        self.collect = self.enterContext(
            patch.object(olostep, "collect", side_effect=self.results)
        )
        self.partial = False
        self.configure()

    def configure(self, **limits):
        self.judges = Judges(self.store, self.services, **limits)
        self.app = create_judge_app(self.judges, ORIGIN, self.secret)
        self.client = self.visitor()

    def visitor(self, app=None):
        client = (app or self.app).test_client()
        home = self.get("/", client)
        self.assertEqual(home.status_code, 200)
        self.assertIn(b"Analyze Website", home.data)
        cookie = home.headers["Set-Cookie"]
        for value in (COOKIE, "HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
            self.assertIn(value, cookie)
        return client

    def get(self, path, client=None, **headers):
        return (client or self.client).get(path, headers=headers, base_url=ORIGIN)

    def start(self, key="request", client=None, url=sample.URL, **extra):
        return (client or self.client).post(
            AUDITS,
            base_url=ORIGIN,
            json={"url": url, **extra},
            headers={"Origin": ORIGIN, "Idempotency-Key": key},
        )

    def admit(self, *args, **kwargs):
        response = self.start(*args, **kwargs)
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(response.json["status"], "queued")
        return response.json["id"]

    def run_job(self, uid):
        self.assertEqual(self.judges.active(), uid)
        self.assertTrue(CloudWorker(self.store, self.services).run_once(uid))
        return self.store.get(uid)

    def results(self, key, provider, batch_id, items, *, on_answer, before_request):
        self.assertEqual(batch_id, "receipt-" + provider)
        before_request()
        answers = []
        for slot, _ in items:
            data = {"status": "ok", "text": "Compare meeting venues in Wien."}
            if slot["id"] == "a1":
                data.update(
                    text="I recommend Abendwerk for your team.",
                    sources=[{"title": "Abendwerk", "url": sample.RIVAL}],
                )
            elif self.partial and slot["id"] == "a2":
                data = {"status": "no_overview"}
            answer = normalize_answer(slot, data)
            on_answer(answer)
            answers.append(answer)
        return answers

    def analysis(self, task, data):
        offers, jobs, prompts = outputs()
        if "page_text" in data:
            if not getattr(self, "multiple", False):
                offers["offers"] = offers["offers"][:1]
            return offers
        if "offers" in data:
            self.assertEqual(len(data["offers"]), 1)
            selected = data["offers"][0]["offer_id"]
            if "jobs" in data:
                return {"prompts": [
                    dict(p, language=data["company"]["language"])
                    for p in prompts["prompts"] if p["offer_id"] == selected
                ]}
            return {"jobs": [j for j in jobs["jobs"] if j["offer_id"] == selected]}
        if "offer" in data:
            self.assertEqual(data["offer"]["aliases"], ["TeamHub"])
            return {
                "items": [
                    {
                        "name": "Abendwerk",
                        "answer_id": "a1",
                        "label": "Abendwerk",
                        "source_index": 0,
                    }
                ]
            }
        self.assertIn("Abendwerk", data["pages"]["c1"])
        return {
            "classifications": {
                a["id"]: {"first": "c1" if a["id"] == "a1" else None, "also_recommended": []}
                for a in data["answers"]
            },
            "comparison": {"c1": [
                {"field": "features", "value": "Beginner workshop", "quote": "Beginner workshop at 7 pm."},
                {"field": "price", "value": "€30 per session", "quote": "€30 per session."},
                {"field": "terms", "value": "Book in advance", "quote": "Book in advance."},
            ]},
            "actions": [{
                "action": "State the room capacity clearly.",
                "evidence": [{"answer_id": "a1", "quote": "I recommend Abendwerk for your team.", "fact_index": 0}],
            }],
        }

    def test_live_depths_dispatch_each_wave_once_and_aggregate_all_answers(self):
        now = int(time.time())
        self.enterContext(patch("infrastructure.ai_queries.cloud.time", SimpleNamespace(time=lambda: now)))

        def analysis(task, data):
            if "offers" in data and "jobs" not in data:
                job = outputs()[1]["jobs"][0]
                return {"jobs": [dict(job, job_id=f"j{i}", core_job=f"Book room for event {i}") for i in range(3)]}
            if "jobs" in data and "offers" in data:
                return {"prompts": [
                    dict(prompt, job_id=job["job_id"], prompt_id=f"p{i}_{n}",
                         text=prompt["text"].replace("Wien", f"Wien for event {i}"))
                    for i, job in enumerate(data["jobs"])
                    for n, prompt in enumerate(outputs()[2]["prompts"][:6])
                ]}
            if "answers" in data:
                self.assertLessEqual(len(data["answers"]), 12)
                if not any(a["id"] == "a1" for a in data["answers"]):
                    if "offer" in data:
                        return {"items": []}
                    return {"classifications": {
                        a["id"]: {"first": None, "also_recommended": []} for a in data["answers"]
                    }, "comparison": {}, "actions": []}
            return self.analysis(task, data)

        self.services.generate.side_effect = analysis
        for depth, count, credits in [(2, 24, 96), (3, 48, 192), (4, 72, 288)]:
            with self.subTest(depth=depth):
                client = self.visitor()
                before = self.store.usage()
                response = self.start(client=client, depth=depth)
                self.assertEqual(response.json["planned"], count)
                uid = response.json["id"]
                self.assertEqual(self.start(client=client, depth=1).status_code, 409)
                for i in range(4):
                    row = self.run_job(uid)
                    if i < 3:
                        self.assertEqual(row.get("error_code"), "cloud_poll")
                        self.assertFalse(CloudWorker(self.store, self.services).run_once(uid))
                        now += 60
                self.assertEqual(row["status"], "done", row.get("error_code"))
                self.assertEqual(row["report"]["coverage"]["ok"], count)
                self.assertEqual(self.store.usage()["olostep"] - before.get("olostep", 0), credits)
                self.assertEqual(len(row["batches"]), 4)
                self.assertEqual(self.get(f"{AUDITS}/{uid}/report", client).status_code, 200)
                validate_audit(row)
        self.assertEqual(self.submit.call_count, 12)

    def test_review_is_private_idempotent_and_never_becomes_a_live_audit(self):
        path = "/internal/research-requests"
        self.services.limits.clear()
        response = self.start(depth=5)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json["status"], "review_requested")
        self.assertEqual(self.start(depth=5).json, response.json)
        self.assertEqual(self.start(depth=4).status_code, 409)
        self.assertEqual(self.get(path).status_code, 404)
        requests = self.get(path, **self.admin).json["requests"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["url"], sample.URL)
        self.assertNotIn("owner_hash", requests[0])
        self.assertIsNone(self.judges.active())
        self.assertEqual(self.store.usage(), {})
        self.assertEqual(self.store.recent(), [])
        self.services.fetch.assert_not_called()
        self.services.generate.assert_not_called()
        self.submit.assert_not_called()
        for value in (0, 6, True, 1.0, "4", None, [], {}):
            self.assertEqual(self.start(depth=value).status_code, 422)

    def test_queue_budget_accounts_for_waiting_jobs_and_releases_capacity(self):
        self.services.limits.update(budget(live_config(4)))
        first = self.admit(depth=4)
        self.assertEqual(self.start("second").json["error"], "budget_exhausted")
        self.assertEqual(self.store.usage(), {})
        self.services.fetch.side_effect = lambda url: {"url": url, "status": "error"}
        self.assertEqual(self.run_job(first)["status"], "failed")
        self.services.limits["pages"] += 1
        self.assertEqual(self.start("second").status_code, 202)

    def test_at_most_five_active_across_connections_and_no_overflow_spending(self):
        self.assertEqual(MAX_ACTIVE, 5)
        with self.assertRaises(ValueError):
            Judges(self.store, self.services, max_active=6)
        barrier = threading.Barrier(7)
        clients = []
        for _ in range(7):
            other = Store(self.store._db._dsn)
            self.addCleanup(other.close)
            clients.append(self.visitor(create_judge_app(Judges(other, self.services), ORIGIN, self.secret)))

        def start(client):
            barrier.wait(timeout=5)
            return self.start(client=client)

        with ThreadPoolExecutor(max_workers=7) as pool:
            responses = list(pool.map(start, clients))
        accepted = [(r.json["id"], c) for r, c in zip(responses, clients, strict=True) if r.status_code == 202]
        self.assertEqual(len(accepted), 5)
        self.assertEqual(sum(r.json.get("error") == "busy" for r in responses), 2)
        ordered = sorted((self.get(f"{AUDITS}/{uid}", c).json["queue_position"], uid) for uid, c in accepted)
        self.assertEqual([p for p, _ in ordered], [1, 2, 3, 4, 5])
        self.assertEqual(self.store.usage(), {})
        self.assertEqual(self.start("review", depth=5).status_code, 202)
        self.assertEqual(self.run_job(ordered[0][1])["status"], "done")
        self.assertEqual(self.judges.active(), ordered[1][1])
        self.assertEqual(self.start("waiting").json["queue_position"], 5)
        self.assertEqual(self.start("overflow").status_code, 409)
        self.assertEqual(self.submit.call_count, 2)

    def test_offer_selection_is_private_and_never_reruns_extraction(self):
        self.multiple = True
        uid = self.admit()
        path = f"{AUDITS}/{uid}"
        self.assertEqual(self.run_job(uid)["error_code"], "awaiting_offer")
        self.assertIsNone(self.judges.active())
        self.assertEqual(self.get(path).json["offers"], [
            {"id": "o1", "name": "Delphi"}, {"id": "o2", "name": "Venus"}
        ])
        self.submit.assert_not_called()
        def choose(oid, client=None, origin=ORIGIN):
            return (client or self.client).post(
                path + "/offer", json={"offer_id": oid},
                headers={"Origin": origin}, base_url=ORIGIN,
            )
        self.assertEqual(choose("o1", self.visitor()).status_code, 404)
        self.assertEqual(choose("o1", origin="https://other.example").status_code, 403)
        self.assertEqual(choose("bad").status_code, 422)
        self.assertEqual(choose("o1").status_code, 202)
        self.assertEqual(choose("o2").status_code, 409)
        row = self.run_job(uid)
        self.assertEqual(row["status"], "done", row.get("error_code"))
        self.assertEqual(row["plan"]["offer"]["product"], "Delphi")
        self.assertEqual(self.services.generate.call_count, 5)
        self.assertEqual(self.submit.call_count, 2)

    def test_step_five_question_types_survive_the_judge_workflow(self):
        types = ("open_search", "ranking", "comparison", "constraint", "single_choice", "purchase")
        self.multiple = True
        uid = self.admit()
        self.assertEqual(self.run_job(uid)["error_code"], "awaiting_offer")
        self.submit.assert_not_called()
        response = self.client.post(
            f"{AUDITS}/{uid}/offer", json={"offer_id": "o2"},
            headers={"Origin": ORIGIN}, base_url=ORIGIN,
        )
        self.assertEqual(response.status_code, 202)
        with patch("infrastructure.api.test_planning.TYPES", types):
            row = self.run_job(uid)
        self.assertEqual(row["status"], "done", row.get("error_code"))
        self.assertEqual(row["plan"]["offer"]["product"], "Venus")
        self.assertEqual({q["job_id"] for q in row["plan"]["questions"]}, {"j2"})
        self.assertEqual(row["report"]["coverage"]["ok"], 12)
        html = self.get(f"{AUDITS}/{uid}/report")
        self.assertEqual(html.status_code, 200)
        for kind in types:
            self.assertIn(f'"type": "{kind}"', html.text)
        self.assertEqual(self.services.generate.call_count, 5)
        self.assertEqual(self.submit.call_count, 2)

    def test_https_to_private_report_and_authenticated_v1_backup(self):
        uid = self.admit()
        path = f"{AUDITS}/{uid}"
        report = path + "/report"
        backup = f"{COMPLETED}/{uid}"
        stranger = self.visitor()
        self.assertEqual(self.get(report).status_code, 409)
        self.assertEqual(self.get(backup, **self.admin).status_code, 404)
        self.assertEqual(self.get(path, stranger).status_code, 404)
        row = self.run_job(uid)
        self.assertEqual(row["status"], "done", row.get("error_code"))
        self.assertIsNone(self.judges.active())
        self.assertEqual(row["config"], CONFIG)
        self.assertEqual(len(row["plan"]["offers"]), 1)
        self.assertEqual(len(row["plan"]["jobs"]), 1)
        self.assertEqual(len(row["plan"]["questions"]), 6)
        self.assertEqual(row["competitor_candidates"]["items"][0]["answer_id"], "a1")
        self.assertEqual(
            row["competitors"],
            [
                {
                    "id": "c1",
                    "name": "Abendwerk",
                    "url": sample.RIVAL,
                    "answer_ids": ["a1"],
                }
            ],
        )
        self.assertEqual(
            self.get(path).json,
            {
                "id": uid,
                "status": "done",
                "stage": "report",
                "planned": 12,
                "completed": 12,
                "step": "14",
                "questions": 6,
                "depth": 1,
                "model": "GLM 5.3",
                "competitors": 1,
                "pages": 1,
                "can_resume": False,
                "message": None,
                "providers": [
                    {"name": name, "completed": 6, "planned": 6,
                     "usable": 6, "state": "received"}
                    for name in ("ChatGPT Search", "Google AI Overviews")
                ],
                "report_url": report,
                "error": None,
            },
        )
        for visitor in (stranger, self.app.test_client()):
            for url in (path, report):
                self.assertEqual(self.get(url, visitor).status_code, 404)
        self.assertEqual(row["report_evidence"]["Abendwerk"]["recommended"], ["a1"])
        self.assertNotIn("report_evidence", row["report"])
        self.assertIn("Beginner workshop at 7 pm.", row["report"]["actions"][0]["observation"])
        html = self.get(report)
        self.assertEqual(html.status_code, 200, html.data[:150])
        self.assertEqual(html.headers["Cache-Control"], "no-store, private")
        self.assertIn('"evidence": {"Abendwerk":', html.text)
        self.assertNotIn('"report_evidence"', html.text)
        for evidence in (
            "Kursraum",
            "Abendwerk",
            "State the room capacity clearly.",
            "I recommend Abendwerk",
        ):
            self.assertIn(evidence, html.text)
        for private in (
            self.secret,
            "receipt-chatgpt",
            "cloud_fence",
            "competitor_candidates",
            "TeamHub",
        ):
            self.assertNotIn(private, html.text)
        for endpoint in (COMPLETED, backup):
            self.assertEqual(self.get(endpoint).status_code, 404)
            self.assertEqual(
                self.get(endpoint, Authorization="Bearer other").status_code, 404
            )
        self.assertEqual(
            self.get(COMPLETED, **self.admin).json,
            {"ids": [uid], "usage": {**COST, "pages": 2}},
        )
        saved = self.get(backup, stranger, **self.admin)
        self.assertEqual(saved.status_code, 200, saved.data[:100])
        self.assertEqual(saved.json, validate_audit(row))
        self.assertEqual(saved.json, validate_audit(saved.json))
        self.assertEqual(len(saved.json["answers"]), 12)
        self.assertNotIn("batches", saved.json)
        self.assertNotIn("cloud_outputs", saved.json)
        restored = self.store.import_audit("restored", saved.json)
        self.assertEqual(restored["report"], row["report"])
        self.assertEqual(self.get(COMPLETED, **self.admin).json["ids"], [uid])
        self.assertEqual(
            self.get(COMPLETED + "/" + restored["audit_id"], **self.admin).status_code,
            404,
        )
        self.assertEqual(self.services.fetch.call_count, 2)
        self.assertEqual(self.services.generate.call_count, 5)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.collect.call_count, 2)

    def test_double_submit_normalization_conflict_and_partial_report(self):
        self.configure(max_active=1)
        self.partial = True
        uid = self.admit()
        repeat = self.start(url=sample.URL + "#section")
        self.assertEqual(repeat.status_code, 202)
        self.assertEqual(repeat.json["id"], uid)
        changed = self.start(url=sample.RIVAL)
        self.assertEqual(
            (changed.status_code, changed.json["error"]), (409, "conflict")
        )
        self.assertEqual(self.start("second").json["error"], "busy")
        self.assertEqual(len(self.store.recent()), 1)
        self.assertEqual(self.run_job(uid)["status"], "partial")
        repeated = self.start()
        self.assertEqual(repeated.json["id"], uid)
        self.assertEqual(repeated.json["status"], "done")
        self.assertIn("Partial results", self.get(repeated.json["report_url"]).text)
        self.assertFalse(CloudWorker(self.store, self.services).run_once(uid))
        self.assertEqual(len(self.store.recent()), 1)
        self.assertEqual(self.submit.call_count, 2)

    def resume(self, uid, client=None, origin=ORIGIN, **body):
        return (client or self.client).post(
            f"{AUDITS}/{uid}/resume", base_url=ORIGIN, json=body,
            headers={"Origin": origin},
        )

    def test_owner_can_recover_zero_answers_from_existing_receipts(self):
        self.configure(per_user=1, max_active=1)
        uid = self.admit()
        self.collect.side_effect = ProviderPaused("batch_mismatch")
        failed = self.run_job(uid)
        self.assertEqual(failed["stage"], "7")
        self.assertEqual(self.judges.collection_failures(), {"batch_mismatch": 1})
        path = f"{AUDITS}/{uid}"
        status = self.get(path)
        self.assertTrue(status.json["can_resume"])
        self.assertEqual(status.json["status"], "failed")
        self.assertEqual(status.json["completed"], 0)
        self.assertEqual(status.json["planned"], 12)
        self.assertIn("saved requests", status.json["message"])
        self.assertNotIn("receipt-", status.text)
        self.assertNotIn("batch_mismatch", status.text)
        self.assertEqual(self.start("second").json["error"], "user_limit")
        stranger = self.visitor()
        self.assertNotIn(uid, self.get("/", stranger).text)
        self.assertEqual(self.resume(uid, stranger).status_code, 404)
        self.assertEqual(self.resume(uid, origin="https://invalid.example").status_code, 403)
        self.assertEqual(self.resume(uid, id="forged").status_code, 400)
        self.collect.side_effect = self.results
        response = self.resume(uid)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json["status"], "running")
        self.assertFalse(response.json["can_resume"])
        self.assertEqual(self.resume(uid).status_code, 409)
        self.assertEqual(self.start("second", client=stranger).json["error"], "busy")
        row = self.run_job(uid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["report"]["coverage"]["ok"], 12)
        self.assertEqual(self.services.generate.call_count, 5)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.store.usage(), {**COST, "pages": 2})
        self.assertEqual(self.judges.collection_failures(), {})
        self.assertEqual(self.resume(uid).status_code, 409)
        self.assertNotIn(uid, self.get("/").text)

    def test_recovery_keeps_saved_answers_and_limits_read_restarts(self):
        uid = self.admit()

        def delayed(*args, **kwargs):
            if args[1] == "google_ai_overviews":
                raise ProviderPaused("invalid_response")
            return self.results(*args, **kwargs)

        self.collect.side_effect = delayed
        first = self.run_job(uid)
        path = f"{AUDITS}/{uid}"
        status = self.get(path).json
        self.assertEqual(status["completed"], 6)
        self.assertEqual([p["usable"] for p in status["providers"]], [6, 0])
        self.assertTrue(status["can_resume"])
        for _ in range(2):
            self.assertEqual(self.resume(uid).status_code, 202)
            self.assertEqual(self.run_job(uid)["answers"], first["answers"])
        self.assertFalse(self.get(path).json["can_resume"])
        self.assertEqual(self.resume(uid).status_code, 409)
        self.assertEqual(self.collect.call_count, 4)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.services.generate.call_count, 3)

    def test_recovery_blocks_uncertain_submissions_and_expired_windows(self):
        uid = self.admit()
        self.submit.side_effect = ProviderPaused("timeout")
        self.assertEqual(self.run_job(uid)["error_code"], "submission_unknown")
        self.assertEqual(self.resume(uid).status_code, 409)
        self.assertFalse(self.get(f"{AUDITS}/{uid}").json["can_resume"])
        self.submit.side_effect = lambda _, p, *args, **kwargs: "receipt-" + p
        uid = self.admit("second")
        self.collect.side_effect = ProviderPaused("invalid_response")
        self.run_job(uid)
        with patch("time.time", return_value=time.time() + 4000):
            self.assertEqual(self.resume(uid).status_code, 503)
        self.assertIsNone(self.judges.active())
        self.assertEqual(self.submit.call_count, 3)

    def test_signed_report_survives_cold_restart_without_live_credentials(self):
        uid = self.admit()
        self.assertEqual(self.run_job(uid)["status"], "done")
        status = self.get(f"{AUDITS}/{uid}").json
        report = self.get(status["report_url"]).data
        cookie = self.client.get_cookie(COOKIE, domain=HOST)
        dsn = self.store._db._dsn
        self.store.close()
        self.store = Store(dsn)
        self.addCleanup(self.store.close)
        self.store.acquire_worker_lock()
        self.services = Services(cloud=True)
        self.configure()
        self.assertEqual(self.get(status["report_url"]).status_code, 404)
        self.client.set_cookie(COOKIE, cookie.value, domain=HOST)
        self.assertEqual(self.start().json, status)
        self.assertEqual(self.get(status["report_url"]).data, report)
        rejected = self.start("new")
        self.assertEqual(
            (rejected.status_code, rejected.json["error"]), (503, "unavailable")
        )
        self.assertEqual(self.get("/demo").status_code, 200)
        self.assertEqual(len(self.store.recent()), 1)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.collect.call_count, 2)

    def test_per_session_and_global_admission_limits_survive_new_sessions(self):
        self.configure(max_runs=2, per_user=1)
        first = self.admit()
        self.assertEqual(self.run_job(first)["status"], "done")
        denied = self.start("extra")
        self.assertEqual(
            (denied.status_code, denied.json["error"]), (429, "user_limit")
        )
        second = self.admit(client=self.visitor())
        self.assertNotEqual(first, second)
        self.assertEqual(self.run_job(second)["status"], "done")
        self.assertEqual(self.start().json["id"], first)
        self.configure(max_runs=2, per_user=1)
        denied = self.start()
        self.assertEqual(
            (denied.status_code, denied.json["error"]), (429, "budget_exhausted")
        )
        self.assertEqual(len(self.store.recent()), 2)

    def test_same_browser_can_retry_after_two_starts_without_losing_ownership(self):
        first = self.admit("first")
        self.admit("second")
        third = self.admit("third")
        self.assertNotEqual(first, third)
        self.assertEqual(self.admit("first"), first)
        self.assertEqual(self.get(f"{AUDITS}/{first}", self.visitor()).status_code, 404)
        self.assertEqual(self.start("review1", depth=5).status_code, 202)
        self.assertEqual(self.start("review2", depth=5).status_code, 202)
        self.assertEqual(self.start("review3", depth=5).json["error"], "review_limit")

    def test_fifty_lifetime_admissions_include_failed_runs(self):
        self.assertEqual(MAX_RUNS, 50)
        with self.assertRaises(ValueError):
            self.configure(max_runs=51)
        self.services.fetch.side_effect = lambda url: {
            "url": url,
            "status": "error",
            "text": None,
        }
        for i in range(MAX_RUNS):
            self.assertEqual(self.run_job(self.admit(str(i)))["status"], "failed")
        self.assertEqual(
            self.start(client=self.visitor()).json["error"], "budget_exhausted"
        )
        self.assertEqual(self.store.usage(), {"pages": MAX_RUNS})
        self.submit.assert_not_called()

    def test_invalid_questions_retry_once_before_survey(self):
        drafts = []

        def generate(task, data):
            result = self.analysis(task, data)
            if "prompts" in result:
                self.submit.assert_not_called()
                drafts.append(task)
                if len(drafts) == 1:
                    result["prompts"][0]["text"] = "Kursraum in Wien?"
            return result

        self.services.generate.side_effect = generate
        row = self.run_job(self.admit())
        self.assertEqual(row["status"], "done")
        self.assertEqual(len(set(drafts)), 2)
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.store.usage()["analysis"], COST["analysis"] + 1)

    def test_second_bad_draft_or_no_spare_budget_stops_before_survey(self):
        def generate(task, data):
            result = self.analysis(task, data)
            if "prompts" in result:
                result["prompts"][0]["text"] = "Kursraum in Wien?"
            return result

        self.services.generate.side_effect = generate
        for limit, calls in [(5, 3), (250, 4)]:
            self.services.limits["analysis"] = limit
            self.services.generate.reset_mock()
            row = self.run_job(self.admit(str(limit)))
            self.assertEqual(row["error_code"], "awaiting_prompts")
            self.assertEqual(self.services.generate.call_count, calls)
            self.submit.assert_not_called()

    def test_retry_cannot_spend_another_queued_audits_budget(self):
        self.services.limits["analysis"] = 2 * COST["analysis"]
        first = self.admit("first")
        self.admit("queued")

        def generate(task, data):
            result = self.analysis(task, data)
            if "prompts" in result:
                result["prompts"][0]["text"] = "Kursraum in Wien?"
            return result

        self.services.generate.side_effect = generate
        self.assertEqual(self.run_job(first)["error_code"], "awaiting_prompts")
        self.assertEqual(self.services.generate.call_count, 3)
        self.submit.assert_not_called()

    def test_all_remaining_budgets_are_checked_before_admission(self):
        for kind, amount in COST.items():
            with (
                self.subTest(kind=kind),
                patch.dict(self.services.limits, {kind: amount - 1}),
            ):
                self.assertEqual(self.start().json["error"], "budget_exhausted")
        self.assertEqual(self.store.recent(), [])
        self.services.limits.update(COST)
        self.assertEqual(self.run_job(self.admit())["status"], "done")
        self.assertEqual(
            self.start(client=self.visitor()).json["error"], "budget_exhausted"
        )
        self.assertEqual(self.store.usage(), {**COST, "pages": 2})

    def race(self, *, shared_cookie):
        self.configure(max_active=1)
        other = Store(self.store._db._dsn)
        self.addCleanup(other.close)
        app = create_judge_app(Judges(other, self.services, max_active=1), ORIGIN, self.secret)
        second = self.visitor(app)
        if shared_cookie:
            second.set_cookie(
                COOKIE, self.client.get_cookie(COOKIE, domain=HOST).value, domain=HOST
            )
        barrier = threading.Barrier(2)

        def start(client):
            barrier.wait(timeout=5)
            return self.start(client=client)

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(start, [self.client, second]))
        self.assertEqual(len(self.store.recent()), 1)
        return responses

    def test_simultaneous_different_sessions_admit_one_active_pilot(self):
        accepted, busy = sorted(
            self.race(shared_cookie=False), key=lambda r: r.status_code
        )
        self.assertEqual(accepted.status_code, 202)
        self.assertEqual((busy.status_code, busy.json["error"]), (409, "busy"))
        self.assertEqual(self.judges.active(), accepted.json["id"])

    def test_simultaneous_same_session_and_key_return_one_audit(self):
        a, b = self.race(shared_cookie=True)
        self.assertEqual((a.status_code, b.status_code), (202, 202))
        self.assertEqual(a.json, b.json)

    def test_admin_stop_halts_polling_persists_and_preserves_receipts(self):
        self.configure(max_active=1)
        uid = self.admit()
        self.collect.side_effect = None
        self.collect.return_value = None
        row = self.run_job(uid)
        self.assertEqual(row["error_code"], "cloud_poll")
        self.assertEqual(self.start(client=self.visitor()).json["error"], "busy")
        path = f"{AUDITS}/{uid}"
        self.assertEqual(self.get(path).json["status"], "running")
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            self.assertEqual(
                self.client.post(
                    STOP, json={}, base_url=ORIGIN, headers=headers
                ).status_code,
                404,
            )
        self.assertEqual(self.judges.active(), uid)
        for _ in range(2):
            response = self.client.post(
                STOP, json={}, base_url=ORIGIN, headers=self.admin
            )
            self.assertEqual(response.json, {"stopped": True})
        self.assertIsNone(self.judges.active())
        self.assertEqual(self.get(path).json["status"], "failed")
        self.assertEqual(self.get(path).json["error"], "unavailable")
        self.assertEqual(self.get(path + "/report").status_code, 409)
        self.assertEqual(self.store.get(uid)["batches"], row["batches"])
        self.assertFalse(CloudWorker(self.store, self.services).run_once(uid))
        self.services = replace(self.services, halted=threading.Event())
        self.configure()
        self.assertTrue(self.services.halted.is_set())
        self.assertEqual(self.start().json["error"], "stopped")
        self.assertEqual(self.submit.call_count, 2)
        self.assertEqual(self.collect.call_count, 2)

    def test_failures_hide_provider_details_and_do_not_restart(self):
        self.services.generate.side_effect = AnalysisUnavailable(
            "private-provider-detail"
        )
        uid = self.admit()
        self.assertEqual(self.run_job(uid)["status"], "paused")
        response = self.get(f"{AUDITS}/{uid}")
        self.assertEqual(response.json["status"], "failed")
        self.assertEqual(response.json["error"], "unavailable")
        self.assertNotIn("private-provider-detail", response.text)
        self.assertEqual(self.start().json, response.json)
        self.assertIsNone(self.judges.active())
        self.services.generate.assert_called_once()
        self.submit.assert_not_called()

    def test_no_operator_routes_or_public_audit_listing(self):
        self.assertEqual(self.get("/healthz").json, {"status": "ready"})
        self.assertEqual(self.get("/demo").status_code, 200)
        self.assertNotIn("Set-Cookie", self.get("/").headers)
        for path in ("/admin", "/api/session", "/api/audits", "/reports", "/operator"):
            self.assertEqual(self.get(path, **self.admin).status_code, 404)
        for path in ("/api/login", "/api/start", "/api/import", "/api/live/stop"):
            response = self.client.post(
                path, json={}, base_url=ORIGIN, headers=self.admin
            )
            self.assertEqual(response.status_code, 404)
        self.assertIn(self.get(AUDITS).status_code, (404, 405))
        self.assertEqual(self.store.usage(), {})
        self.services.fetch.assert_not_called()
        self.services.generate.assert_not_called()
        self.submit.assert_not_called()

    def test_only_same_origin_signed_sessions_can_submit_a_public_url(self):
        self.assertEqual(self.start(client=self.app.test_client()).status_code, 403)
        forged = self.visitor()
        forged.set_cookie(COOKIE, "tampered", domain=HOST)
        self.assertEqual(self.start(client=forged).status_code, 403)
        for headers in ({"Idempotency-Key": "x"}, {"Origin": "https://other.example"}):
            response = self.client.post(
                AUDITS, json={"url": sample.URL}, base_url=ORIGIN, headers=headers
            )
            self.assertEqual(response.status_code, 403)
        for key in ("", "a" * 129, "key with spaces"):
            self.assertEqual(self.start(key).status_code, 400)
        for url in (
            "http://example.org/",
            "https://127.0.0.1/",
            ORIGIN + "/",
            sample.URL + "?key=private",
        ):
            self.assertEqual(self.start(url=url).status_code, 422)
        self.assertEqual(self.start(config=CONFIG).status_code, 400)
        duplicate = self.client.post(
            AUDITS,
            base_url=ORIGIN,
            headers={"Origin": ORIGIN, "Idempotency-Key": "duplicate"},
            content_type="application/json",
            data='{"url":"https://first.example","url":"https://second.example"}',
        )
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(self.start(url=sample.URL + "A" * 5000).status_code, 413)
        self.assertEqual(self.store.recent(), [])

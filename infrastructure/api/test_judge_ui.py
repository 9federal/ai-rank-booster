"""Exercise the judge app and simulated worker results without network access."""

import os
import time
import unittest
import uuid
from contextlib import closing
from unittest.mock import patch

from infrastructure.ai_queries import build_attempts
from infrastructure.ai_queries.cloud import CONFIG, COST
from infrastructure.database import Store
from infrastructure.database.judge import Judges

from .check_contract import example
from .judge import create_judge_app
from .runner import Services
from .test_planning import QUESTIONS

ORIGIN = "https://judge.example"
AUDITS = "/judge/audits"
AUDIT = AUDITS + "/test-1"
REPORT = AUDIT + "/report"


def progress(stage, completed=0, status="running", error=None):
    return {
        "id": "test-1",
        "status": status,
        "stage": stage,
        "completed": completed,
        "planned": 12,
        "error": error,
        "report_url": REPORT if status == "done" else None,
    }


@unittest.skipUnless(os.getenv("GEOLAB_TEST_UI") == "1", "optional browser tests")
class JudgeScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        playwright = cls.enterClassContext(sync_playwright())
        cls.browser = playwright.chromium.launch(
            executable_path=os.getenv("GEOLAB_CHROMIUM_PATH") or None
        )
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.store = self.enterContext(closing(Store(":memory:")))
        services = Services(
            generate=self.fail,
            olostep_key="simulation",
            olostep_until=int(time.time()) + 600,
            limits=COST,
        )
        self.judges = Judges(self.store, services)
        app = create_judge_app(self.judges, ORIGIN, "x" * 32)
        # Chromium manages the session cookie, including rotation and Secure flags.
        self.client = app.test_client(use_cookies=False)
        self.integrated = False
        self.posts = []
        self.reads = 0
        self.errors = []
        self.create = progress("reading", status="queued")
        self.result = progress("collecting", 8)
        self.context = self.browser.new_context()
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.route)
        page = self.page = self.context.new_page()
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.on(
            "console",
            lambda message: (
                self.errors.append(message.text)
                if "Content Security Policy" in message.text
                else None
            ),
        )
        page.set_default_timeout(7000)
        page.goto(ORIGIN)

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def route(self, route):
        request = route.request
        if not request.url.startswith(ORIGIN + "/"):
            self.errors.append("Unexpected external request")
            return route.abort()
        path = request.url[len(ORIGIN) :]
        if self.integrated or path not in (AUDITS, AUDIT, REPORT):
            with self.client.open(
                path,
                base_url=ORIGIN,
                method=request.method,
                headers=request.all_headers(),
                data=request.post_data_buffer,
            ) as response:
                return route.fulfill(
                    status=response.status_code,
                    body=response.data,
                    headers=dict(response.headers),
                )
        if path == AUDITS and request.method == "POST":
            self.posts.append(
                (request.headers.get("idempotency-key"), request.post_data_json)
            )
            data = self.create
        elif path == AUDIT and request.method == "GET":
            self.reads += 1
            data = self.result
        elif path == REPORT and request.method == "GET":
            return route.fulfill(content_type="text/html", body="<h1>Test report</h1>")
        else:
            self.fail(f"Unexpected request to {path}")
        if data is None:
            return route.abort()
        return route.fulfill(status=200 if "id" in data else 409, json=data)

    def start(self):
        self.page.get_by_label("Website URL").fill("https://workshop.example/rooms")
        self.page.get_by_role("button", name="Analyze Website").click()

    def test_depth_choices_and_research_request_without_audit(self):
        self.integrated = True
        page = self.page
        self.assertEqual(page.get_by_role("radio").count(), 5)
        for choice, count in (("Quick", "12"), ("Repeat", "24"), ("Two jobs", "48"),
                              ("Pilot", "72"), ("Research 5", "1,728")):
            page.locator("#depth label").filter(has_text=choice).click()
            self.assertIn(f"{count} AI requests", page.inner_text("#estimate"))
        self.assertIn("No operator", page.inner_text("#depth-note"))
        page.fill("#url", "example.org")
        page.get_by_role("button", name="Request review").click()
        page.get_by_text("Research request saved", exact=True).wait_for()
        self.assertEqual(len(self.judges.research_requests()), 1)
        self.assertIsNone(self.judges.active())
        self.assertEqual(self.store.usage(), {})
        self.assertTrue(page.locator("#progress").is_hidden())
        page.locator("#reset").click()
        page.locator("#depth label").filter(has_text="Quick").click()
        self.start()
        page.get_by_text("Your audit is queued").wait_for()
        self.assertIsNotNone(self.judges.active())

    def test_depth_retry_restores_selection_and_queue_position(self):
        page = self.page
        page.locator("#depth label").filter(has_text="Pilot").click()
        self.create = None
        self.start()
        page.locator("#start-error").wait_for()
        page.reload()
        self.assertTrue(page.get_by_role("radio", name="Pilot").is_checked())
        self.create = progress("reading", status="queued") | {
            "queue_position": 4, "depth": 4, "questions": 18, "planned": 72
        }
        self.start()
        page.get_by_text("Queue position 4").wait_for()
        self.assertIn("3 audits ahead", page.inner_text("#status"))
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(self.posts[0][1]["depth"], 4)

    def test_judge_session_and_real_queue(self):
        self.integrated = True
        self.assertEqual(
            self.page.evaluate("getComputedStyle(document.body).display"), "grid"
        )
        self.assertEqual(self.page.evaluate("document.cookie"), "")
        self.start()
        self.page.get_by_text("Your audit is queued").wait_for()
        uid = self.judges.active()
        self.assertIsNotNone(uid)
        self.store.claim_cloud(uid, int(time.time()))
        self.store.update(uid, stage="6")
        self.page.reload()
        self.page.get_by_text("0/12").wait_for()
        self.assertEqual(self.page.locator("li.complete").count(), 3)
        self.context.clear_cookies()
        self.page.reload()
        self.page.get_by_text("Audit unavailable", exact=True).wait_for()
        self.assertEqual(self.judges.active(), uid)

    def test_start_keeps_origin_without_disclosing_the_landing_query(self):
        self.integrated = True
        self.page.goto(ORIGIN + "/?source=private")
        with self.page.expect_response(ORIGIN + AUDITS) as sent:
            self.start()
        self.assertEqual(sent.value.status, 202)
        headers = sent.value.request.all_headers()
        self.assertEqual(headers["origin"], ORIGIN)
        self.assertEqual(headers["referer"], ORIGIN + "/")
        self.assertEqual(len(self.store.recent()), 1)

    def test_expired_session_then_open_a_partial_report(self):
        self.integrated = True
        self.context.clear_cookies()
        self.start()
        self.page.get_by_text("Allow cookies", exact=False).wait_for()
        self.assertIsNone(self.judges.active())
        self.page.reload()
        self.start()
        self.page.get_by_text("Your audit is queued").wait_for()
        uid = self.judges.active()
        # Substitute a fictional completed audit only at the worker boundary.
        with patch.object(
            self.judges, "get", return_value=example() | {"audit_id": uid}
        ):
            self.page.wait_for_url(f"{ORIGIN}{AUDITS}/{uid}/report")
            self.page.locator(".combined-plot").wait_for()
            self.assertEqual(self.page.locator(".finding b").inner_text(), "2 of 4")
            self.assertEqual(self.page.locator("[data-edge], [data-mode]").count(), 0)
            self.page.get_by_role("button", name="All 2 brands").click()
            self.page.locator("dialog .ranks").wait_for()
            self.page.keyboard.press("Escape")
            self.page.locator("[data-nav=edits]").first.click()
            self.page.locator("[data-action]").first.click()
            self.page.locator(".reader").wait_for()

    def test_create_progress_reload_and_report(self):
        page = self.page
        self.start()
        page.get_by_text("Your audit is queued").wait_for()
        self.assertEqual(page.locator("li.complete").count(), 0)
        page.get_by_text("8/12").wait_for()
        self.assertEqual(page.locator("li.complete").count(), 3)
        self.assertEqual(
            page.locator("li.active").get_attribute("data-stage"), "collecting"
        )
        self.assertEqual(page.locator("#lights .received").count(), 8)
        self.assertTrue(page.locator("#recovery").is_hidden())
        self.assertTrue(page.locator(".preview").is_hidden())
        self.assertEqual(len(self.posts), 1)
        key, body = self.posts[0]
        self.assertEqual(uuid.UUID(key).version, 4)
        self.assertEqual(body, {"url": "https://workshop.example/rooms", "depth": 1})
        self.result = progress("competitors", 12)
        page.reload()
        page.wait_for_selector("[data-stage=competitors][aria-current=step]")
        self.assertEqual(page.inner_text("#responses"), "12/12")
        self.result = progress("report", 12, status="done")
        page.wait_for_url(ORIGIN + REPORT)
        self.assertEqual(len(self.posts), 1)

    def test_model_provider_progress_and_failed_attempts(self):
        page = self.page
        page.emulate_media(reduced_motion="reduce")
        self.create = progress("questions") | {
            "step": "5",
            "questions": 6,
            "model": "Test Model",
        }
        self.start()
        page.locator("li.active").filter(
            has_text="Generating 6 buyer questions"
        ).wait_for()
        self.assertIn("Test Model", page.inner_text("li.active"))
        self.assertNotIn("Grok", page.inner_text("#audit"))
        bar = page.get_by_role("progressbar", name="Audit progress")
        self.assertEqual(bar.evaluate("e => [e.value, e.max]"), [2, 6])

        self.result = progress("collecting", 8) | {
            "questions": 6,
            "providers": [
                {
                    "name": "ChatGPT Search",
                    "planned": 6,
                    "completed": 6,
                    "usable": 6,
                    "state": "received",
                },
                {
                    "name": "Google AI Overviews",
                    "planned": 6,
                    "completed": 2,
                    "usable": 1,
                    "state": "submitted",
                },
            ],
        }
        page.reload()
        page.wait_for_selector("#meter")
        self.assertIn("7 usable answers", page.inner_text("#dial-caption"))
        self.assertEqual(page.locator("#lights .received").count(), 7)
        self.assertEqual(page.locator("#lights .missing").count(), 1)
        self.assertEqual(
            page.locator(".service-count").all_inner_texts(), ["6 of 6", "2 of 6"]
        )
        self.assertAlmostEqual(bar.evaluate("e => e.value"), 3 + 8 / 12)
        for width in (320, 375, 570, 571, 768, 1440):
            page.set_viewport_size({"width": width, "height": 720})
            self.assertTrue(
                page.evaluate("document.body.scrollWidth <= innerWidth"), width
            )
        self.result = progress("competitors", 12) | {
            "step": "9",
            "competitors": 8,
            "pages": 1,
        }
        page.reload()
        page.locator("li.active").filter(has_text="8 competitors").wait_for()
        self.assertIn("1 page", page.inner_text("li.active"))
        self.assertEqual(bar.evaluate("e => e.value"), 4)
        self.assertEqual(len(self.posts), 1)

    def test_select_offer_once_then_continue_without_another_start(self):
        page = self.page
        self.create = {
            "id": "test-1",
            "status": "choosing",
            "stage": "product",
            "offers": [{"id": "o1", "name": "First"}, {"id": "o2", "name": "Second"}],
        }
        sent = []

        def choose(route):
            sent.append(route.request.post_data_json)
            route.fulfill(status=202, json=progress("product") | {"step": "4"})

        page.route(ORIGIN + AUDIT + "/offer", choose)
        self.start()
        page.get_by_role("button", name="Second").press("Enter")
        page.locator("li.active").filter(has_text="what buyers want").wait_for()
        self.assertEqual(sent, [{"offer_id": "o2"}])
        self.assertTrue(page.locator("#offers").is_hidden())
        self.assertEqual(len(self.posts), 1)

    def test_resume_from_pause_and_landing_rechecks_without_new_audit(self):
        page = self.page
        self.create = progress("collecting", 2, "failed") | {
            "message": "A service took longer than expected.",
            "can_resume": True,
        }
        sent = []

        def resume(route):
            sent.append((route.request.method, route.request.post_data_json))
            if len(sent) == 1:
                return route.fulfill(status=409, json={"error": "busy"})
            return route.abort()

        page.route(ORIGIN + AUDIT + "/resume", resume)
        self.start()
        page.get_by_text("A service took longer than expected.").wait_for()
        page.get_by_role("button", name="Check saved results").click()
        page.locator("#status").filter(has_text="queue is full").wait_for()
        page.get_by_role("button", name="Back to website entry").click()
        page.get_by_role("button", name="Resume workshop.example (2 recorded)").click()
        page.get_by_text("8/12").wait_for()
        self.assertEqual(sent, [("POST", {}), ("POST", {})])
        self.assertEqual(self.reads, 1)
        self.assertEqual(len(self.posts), 1)

    def test_signed_landing_page_recovers_worker_after_storage_loss(self):
        self.integrated = True
        self.start()
        page = self.page
        page.get_by_text("Your audit is queued").wait_for()
        uid = self.judges.active()
        self.store.claim_cloud(uid, int(time.time()))
        questions = [
            {"id": f"q{i}", "text": text} for i, text in enumerate(QUESTIONS, 1)
        ]
        batches = {
            p + ":1": {"id": "private-" + p, "state": "submitted"}
            for p in CONFIG["providers"]
        }
        self.store.update(
            uid,
            status="paused",
            error_code="collection_timeout",
            stage="7",
            attempts=build_attempts(questions, **CONFIG),
            batches=batches,
        )
        page.evaluate("sessionStorage.clear()")
        page.reload()
        page.get_by_role("button", name="Resume workshop.example").click()
        page.get_by_text("Waiting for the first answers.", exact=False).wait_for()
        self.assertNotIn("private-", page.content())
        self.assertEqual(self.judges.active(), uid)
        row = self.store.get(uid)
        self.assertEqual(row["cloud_resumes"], 1)
        self.assertEqual(row["batches"], batches)
        self.assertEqual(self.store.usage(), {})

    def test_network_loss_requires_explicit_same_key_retry(self):
        self.create = None
        self.start()
        self.page.wait_for_selector("#start-error")
        self.page.reload()
        self.page.wait_for_selector("#start-error")
        self.assertEqual(len(self.posts), 1)
        self.create = progress("product")
        self.page.get_by_role("button", name="Analyze Website").click()
        self.page.wait_for_selector("[data-stage=product].active")
        self.assertEqual(self.posts[0], self.posts[1])

    def test_status_errors_only_repeat_reads(self):
        self.create = progress("collecting", 4)
        self.result = None
        self.start()
        self.page.get_by_text("4/12").wait_for()
        self.page.reload()
        self.page.wait_for_selector("#refresh")
        self.result = progress("report", 12, status="done") | {
            "report_url": "https://other.example/report"
        }
        with self.page.expect_response("**/judge/audits/test-1"):
            self.page.get_by_role("button", name="Check status").click()
        self.result = progress("report", 12, status="failed", error="timeout")
        self.page.get_by_role("button", name="Check status").click()
        self.page.get_by_text("Audit stopped").wait_for()
        self.assertTrue(self.page.locator("#open-report").is_hidden())
        self.assertEqual(len(self.posts), 1)
        self.assertGreaterEqual(self.reads, 3)
        self.page.get_by_role("button", name="Back to website entry").click()
        self.assertTrue(self.page.locator("#url").is_visible())

    def test_invalid_input_limits_and_demo(self):
        page = self.page
        page.fill("#url", "http://private.example")
        page.press("#url", "Enter")
        page.get_by_text("Enter a public HTTPS address", exact=False).wait_for()
        page.fill("#url", "https://workshop.example/rooms?private=example")
        page.press("#url", "Enter")
        page.locator("#start-error").filter(
            has_text="Remove query parameters"
        ).wait_for()
        self.assertNotIn("private", page.evaluate("JSON.stringify(sessionStorage)"))
        self.assertIn("OpenRouter", page.inner_text("#hint"))
        self.assertIn("Olostep", page.inner_text("#hint"))
        self.assertEqual(self.posts, [])
        for error, text in (
            ("busy", "queue is full"),
            ("budget_exhausted", "live audit limit"),
            ("user_limit", "session has reached"),
            ("stopped", "audits are paused"),
            ("unavailable", "audits are unavailable"),
            ("conflict", "different website"),
            ("invalid_url", "public HTTPS address"),
        ):
            self.create = {"error": error}
            self.start()
            page.locator("#start-error").filter(has_text=text).wait_for()
        with page.expect_popup() as demo:
            page.get_by_role("link", name="Explore Demo").click()
        demo.value.wait_for_url(ORIGIN + "/demo")
        demo.value.locator(".finding b").wait_for()
        self.assertEqual(demo.value.locator(".finding b").inner_text(), "2 of 4")
        self.assertEqual(len(self.posts), 7)

    def test_flow_demo_at_both_scenarios_and_mobile_widths(self):
        page = self.page
        self.assertTrue(
            page.evaluate("document.fonts.check('16px \"Instrument Sans\"')")
        )
        page.goto(ORIGIN + "/demo#15000")
        self.assertEqual(page.locator("[data-mode], .replay").count(), 0)
        self.assertEqual(page.locator(".ribbon").count(), 4)
        self.assertIn("€30 per session", page.locator(".comparison").inner_text())
        page.locator(".comparison .excerpt").click()
        page.get_by_text("Fictional page excerpt").wait_for()
        page.keyboard.press("Escape")
        for tab in ("overview", "answers", "edits"):
            page.locator(f"nav [data-nav={tab}]").click()
            for width in (320, 375, 640, 768, 1024, 1440):
                page.set_viewport_size({"width": width, "height": 780})
                self.assertTrue(
                    page.evaluate("document.body.scrollWidth <= innerWidth"),
                    (tab, width),
                )
        page.locator("nav [data-nav=overview]").click()
        page.locator(".ribbon").first.press("Enter")
        page.locator(".reader").wait_for()
        self.assertRegex(page.locator("#live").inner_text(), r" · \d+ answers?$")
        page.get_by_role("link", name="€25 budget").click()
        page.locator(".finding b").wait_for()
        self.assertEqual(page.locator(".finding b").inner_text(), "4 of 4")
        self.assertEqual(self.posts, [])

    def test_only_required_design_files_are_public(self):
        for path in (
            "/flow2/data.py",
            "/flow2/README.md",
            "/flow2/model.test.js",
            "/flow2/../judge.py",
            "/flow2/merge.py",
            "/demo?scenario=unknown",
        ):
            with self.client.get(path, base_url=ORIGIN) as response:
                self.assertEqual(response.status_code, 404, path)
        with self.client.get("/flow2/latin.woff2", base_url=ORIGIN) as response:
            self.assertEqual(response.data[:4], b"wOF2")

    def test_widths_on_form_and_during_collection(self):
        page = self.page
        for section in ("#start", "#audit"):
            if section == "#audit":
                self.create = progress("collecting", 8)
                self.start()
                page.get_by_text("8/12").wait_for()
            for width in (320, 375, 600, 768, 900, 1024, 1280, 1440):
                page.set_viewport_size({"width": width, "height": 720})
                self.assertTrue(page.is_visible(section))
                self.assertTrue(
                    page.evaluate("document.body.scrollWidth <= innerWidth"),
                    (section, width),
                )

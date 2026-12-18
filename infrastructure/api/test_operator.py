"""Opt-in Chromium tests against an isolated local server and a disposable database."""

import json
import os
import secrets
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from werkzeug.serving import WSGIRequestHandler, make_server

from infrastructure.api import sample
from infrastructure.api.runner import Services, Worker
from infrastructure.api.web import create_app
from infrastructure.database import Store


class QuietHandler(WSGIRequestHandler):
    def log_request(self, *args, **kwargs):
        pass  # Keep private report links out of test output.


@unittest.skipUnless(os.getenv("GEOLAB_TEST_UI") == "1", "optional browser tests")
class OperatorTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        store = Store(":memory:")
        self.addCleanup(store.close)
        worker = Worker(store, Services(fetch=sample.fetch))
        worker.start()
        self.addCleanup(worker.close)
        secret = secrets.token_urlsafe(32)
        # Bind port zero before setting the exact allowed origin.
        server = make_server("127.0.0.1", 0, None, request_handler=QuietHandler)
        self.addCleanup(server.server_close)
        origin = f"http://127.0.0.1:{server.server_port}"
        server.app = create_app(store, worker, secret=secret, origin=origin)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(
            executable_path=os.getenv("GEOLAB_CHROMIUM_PATH") or None
        )
        self.addCleanup(browser.close)
        self.errors = []
        page = self.page = browser.new_page()
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.route(
            "**/*",
            lambda route: (
                route.continue_()
                if route.request.url.startswith(origin + "/")
                else route.abort()
            ),
        )
        page.set_default_timeout(6000)
        page.goto(origin)
        page.fill("#secret", secret)
        self.click("Sign in")
        page.wait_for_selector("#workspace")

    def click(self, name):
        self.page.get_by_role("button", name=name, exact=True).click()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def test_planning_handoffs_and_deduplication(self):
        from .test_planning import fetch, outputs

        page = self.page
        offers, jobs, prompts = outputs()
        with patch.dict(sample.PAGES, {sample.URL: fetch(sample.URL)["text"]}):
            page.fill("#url", sample.URL)
            self.click("Start audit")
            page.wait_for_selector(".handoff textarea")
        for result, stage, expected in (
            (offers, 4, offers),
            (
                jobs,
                5,
                {"company": offers["company"], "offers": offers["offers"], **jobs},
            ),
        ):
            page.fill(".handoff textarea", json.dumps(result))
            self.click("Continue")
            with page.expect_download() as downloaded:
                self.click(f"Download input for step {stage}")
            self.assertEqual(json.loads(downloaded.value.path().read_bytes()), expected)
        self.click("Review buyer jobs")
        page.get_by_role("button", name="Download input for step 4").wait_for()
        self.assertEqual(
            json.loads(page.locator(".handoff textarea").input_value()), jobs
        )
        self.click("Continue")
        page.get_by_role("button", name="Download input for step 5").wait_for()
        page.fill(".handoff textarea", json.dumps(prompts))
        self.click("Continue")
        page.wait_for_selector(".slot.waiting")
        self.assertEqual(page.locator(".slot.waiting").count(), 36)

    def test_judge_walkthrough_without_operator_access_or_javascript(self):
        offline = Path(__file__).resolve().parents[1] / "demo.html"
        origin = self.page.url
        page = self.page.context.browser.new_page(java_script_enabled=False)
        self.addCleanup(page.close)
        page.set_default_timeout(4000)
        page.goto(origin + "demo")
        page.get_by_text("Run demo again").click()
        for width in (1280, 360):
            page.set_viewport_size({"width": width, "height": 800})
            if width == 360:
                page.context.set_offline(True)
                page.goto(offline.as_uri())
            score = page.locator(".scenario:visible .score strong")
            self.assertEqual(score.inner_text(), "50%")
            page.get_by_label("€25 or less").check()
            self.assertEqual(score.inner_text(), "100%")
            page.locator("#budget .summary a").click()
            page.locator("#budget-actions + article a").first.click()
            page.wait_for_url("**#budget-answer-a2")
            page.locator("#budget-answer-a2 a").click()
            page.wait_for_url("**#budget-source-1")
            self.assertIn("€25", page.locator("#budget-source-1").inner_text())
            self.assertTrue(page.evaluate("document.body.scrollWidth <= innerWidth"))

    def test_import_only_shares_selected_evidence_and_revokes_after_reload(self):
        page = self.page
        self.assertEqual(page.locator("html").get_attribute("lang"), "en")
        self.click("Open example")
        page.wait_for_selector(".score")
        self.assertEqual(
            page.locator(".score .sample-size").inner_text(),
            "4 usable answers from 6 attempts",
        )
        self.assertEqual(page.locator(".scoreline strong").inner_text(), "50%")
        self.assertEqual(
            page.locator(".scoreline span").inner_text(),
            "2 of 4 answers recommend Kursraum.",
        )
        with page.expect_download() as downloaded:
            self.click("JSON")
        self.click("Import JSON")
        page.locator("#modal input").set_input_files(
            {
                "name": "audit.json",
                "mimeType": "application/json",
                "buffer": downloaded.value.path().read_bytes(),
            }
        )
        self.click("Import")
        page.wait_for_selector(".audit-head .badge:text('Imported audit')")
        self.click("Share")
        first = page.locator(".share-choice input").first
        first.check()
        self.assertEqual(
            page.locator("#modal .note").inner_text(),
            "1 answer selected · 0 suggested changes",
        )
        self.click("Revoke all links")
        self.click("Cancel")
        self.assertTrue(first.is_checked())
        with page.expect_download() as exported:
            self.click("Download HTML")
        self.click("Create a 1-hour link")
        link = page.locator("#modal-body a").get_attribute("href")
        public = page.request.get(link)
        self.assertEqual(public.status, 200)
        for html in (public.text(), exported.value.path().read_text(encoding="utf-8")):
            self.assertIn(sample.reply({"id": "a1"})(sample.QUESTION)["text"], html)
            self.assertNotIn(sample.reply({"id": "a2"})(sample.QUESTION)["text"], html)
        self.click("More sharing and download options")
        self.assertTrue(first.is_checked())
        page.reload()
        page.locator(".history-item").first.click()
        self.click("Share")
        self.click("Revoke all links")
        self.click("Revoke all links")
        page.wait_for_selector("#modal", state="hidden")
        self.assertEqual(page.request.get(link).status, 404)
        self.click("Sign out")
        page.wait_for_selector("#auth")
        self.assertTrue(page.evaluate("!sessionStorage.getItem('geolab.session')"))

    def test_late_answer_preserves_next_draft_and_resume_keeps_evidence(self):
        page = self.page
        page.fill("#url", sample.URL)
        self.click("Start audit")
        with page.expect_download() as downloaded:
            self.click("Download input for step 3")
        self.assertTrue(downloaded.value.suggested_filename.endswith("-step3.json"))
        self.assertEqual(
            json.loads(downloaded.value.path().read_bytes()),
            {"url": sample.URL, "page_text": sample.PAGES[sample.URL]},
        )
        page.fill(".handoff textarea", json.dumps(sample.plan(None, None)))
        self.click("Continue")
        pending = []
        page.route("**/answers/a1", pending.append)
        page.locator(".slot.waiting").first.click()
        text = "<img src=x onerror='alert(1)'>"
        editor = page.locator("#modal textarea").first
        editor.fill(text)
        with page.expect_request("**/answers/a1"):
            self.click("Save answer")
        self.click("Close")
        page.locator(".slot.waiting").nth(1).click()
        editor.fill("Draft")
        pending[0].continue_()
        page.wait_for_selector(".slot.ok")
        self.assertTrue(editor.is_visible())
        self.assertEqual(editor.input_value(), "Draft")
        self.click("Close")
        self.click("Stop")
        self.click("Stop audit")
        self.click("Resume manually")
        page.locator("#modal .primary").click()
        page.wait_for_selector(".slot.waiting:enabled")
        self.assertEqual(page.locator(".slot.waiting").count(), 5)
        page.locator(".slot.ok").click()
        self.assertEqual(page.locator("#modal .raw").inner_text(), text)
        self.assertEqual(page.locator("#modal img").count(), 0)

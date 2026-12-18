"""Use the isolated operator browser with in-process provider doubles only."""

import json
import os
import time
import unittest
from unittest.mock import patch

from infrastructure.ai_queries import ProviderPaused, normalize_answer
from infrastructure.integrations import grok, olostep

from . import sample, test_operator
from .runner import Services


@unittest.skipUnless(os.getenv("GEOLAB_TEST_UI") == "1", "optional browser tests")
class SurveyScreenTests(unittest.TestCase):
    click = test_operator.OperatorTests.click
    tearDown = test_operator.OperatorTests.tearDown

    def setUp(self):
        until = int(time.time()) + 600
        self.services = Services(
            fetch=sample.fetch,
            olostep_key="simulation",
            olostep_until=until,
            grok_key="simulation",
            grok_until=until,
            limits={"survey": 120, "olostep": 100, "grok": 1, "pages": 2},
        )
        self.submit = self.enterContext(
            patch.object(olostep, "submit", return_value="receipt-test")
        )
        self.collect = self.enterContext(patch.object(olostep, "collect"))
        self.ask = self.enterContext(
            patch.object(grok, "ask", return_value={"status": "ok", "text": "Test"})
        )
        with patch.object(test_operator, "Services", return_value=self.services):
            test_operator.OperatorTests.setUp(self)

    def test_depths_and_responsive_width(self):
        page = self.page
        page.set_viewport_size({"width": 320, "height": 700})
        page.locator("#depth").focus()
        self.assertEqual(page.locator("#depth").input_value(), "0")
        for depth in range(1, 15):
            page.keyboard.press("ArrowRight")
            if depth <= 4:
                attempts = [12, 24, 48, 72][depth - 1]
                credits = attempts * 4
            else:
                questions = 120 * (depth - 4) + 24
                attempts, credits = questions * 12, questions * 40
            figures = page.locator("#workload strong").all_text_contents()
            self.assertEqual(figures[1:], [f"{attempts:,}", f"{credits:,}"])
            self.assertEqual(page.is_disabled("#begin"), depth > 4)
            self.assertTrue(page.evaluate("document.body.scrollWidth <= innerWidth"))
        self.assertEqual(page.locator(".history-item").count(), 0)
        self.click("Demo")
        self.click("Open demo")
        page.wait_for_url("**/demo")

    def test_public_report_server_shows_import_only(self):
        page = self.page
        page.route(
            "**/api/session",
            lambda route: route.fulfill(
                json={
                    "authenticated": True,
                    "local": False,
                    "providers": [],
                    "limits": {},
                    "usage": {},
                }
            ),
        )
        page.route("**/api/audits", lambda route: route.fulfill(json={"audits": []}))
        page.reload()
        page.wait_for_selector("#reports")
        for control in ("#new", "#create", "#sample", ".usage"):
            self.assertFalse(page.is_visible(control))
        page.set_viewport_size({"width": 320, "height": 700})
        self.assertTrue(page.evaluate("document.body.scrollWidth <= innerWidth"))
        self.click("Choose a report")
        page.wait_for_selector("#modal input[type=file]")

    def test_review_jobs_and_estimate_after_deduplication(self):
        self.review_two_jobs(shared_offer=True)

    def test_depth_three_selects_jobs_from_two_different_offers(self):
        self.review_two_jobs(shared_offer=False)
        details = self.page.locator(".question-links").first
        self.assertEqual(details.inner_text(), "2 offers · 2 buyer jobs")

    def review_two_jobs(self, *, shared_offer):
        from .test_planning import fetch, outputs

        page = self.page
        offers, jobs, prompts = outputs()
        if shared_offer:
            for job in jobs["jobs"]:
                job["offer_id"] = "o1"
            for prompt in prompts["prompts"]:
                prompt["offer_id"] = "o1"
        self.enterContext(
            patch.dict(sample.PAGES, {sample.URL: fetch(sample.URL)["text"]})
        )
        for _ in range(3):
            page.locator("#depth").press("ArrowRight")
        page.fill("#url", sample.URL)
        self.click("Start audit")
        page.fill(".handoff textarea", json.dumps(offers))
        self.click("Continue")
        page.get_by_role("button", name="Download input for step 4").wait_for()
        extra = jobs["jobs"][0] | {"job_id": "j3"}
        page.fill(".handoff textarea", json.dumps({"jobs": [*jobs["jobs"], extra]}))
        self.assertIn("up to 2 jobs across all offers", page.inner_text(".job-picker"))
        page.locator(".job-picker input").last.uncheck()
        self.click("Continue")
        self.click("Review buyer jobs")
        choices = page.locator(".job-picker input")
        choices.last.uncheck()
        self.assertEqual(
            json.loads(page.input_value(".handoff textarea"))["jobs"], jobs["jobs"][:1]
        )
        choices.last.check()
        self.assertEqual(json.loads(page.input_value(".handoff textarea")), jobs)
        self.click("Continue")
        page.get_by_role("button", name="Download input for step 5").wait_for()
        page.fill(".handoff textarea", json.dumps(prompts))
        self.click("Continue")
        summary = page.inner_text(".plan-summary")
        self.assertIn("12 wordings → 6 unique questions", summary)
        self.assertIn("24 attempts", summary)
        self.assertIn("96 Olostep credits", summary)
        self.assertEqual(page.locator(".batch").count(), 4)
        self.submit.assert_not_called()

    def test_quick_and_repeat_replace_a_previous_job_on_selection(self):
        from .test_planning import fetch, outputs

        page = self.page
        offers, jobs, _ = outputs()
        self.enterContext(
            patch.dict(sample.PAGES, {sample.URL: fetch(sample.URL)["text"]})
        )
        for depth in ("Quick", "Repeat"):
            self.click(depth)
            page.fill("#url", sample.URL)
            self.click("Start audit")
            page.fill(".handoff textarea", json.dumps(offers))
            self.click("Continue")
            page.get_by_role("button", name="Download input for step 4").wait_for()
            page.fill(".handoff textarea", json.dumps(jobs))
            choices = page.locator(".job-picker input")
            choices.first.check()
            choices.last.check()
            self.assertFalse(choices.first.is_checked())
            self.assertEqual(
                json.loads(page.input_value(".handoff textarea"))["jobs"],
                jobs["jobs"][1:],
            )
            self.click("New audit")

    def test_combined_plan_preserves_both_offers_on_shared_questions(self):
        from .test_planning import fetch, outputs

        page = self.page
        offers, jobs, prompts = outputs()
        self.enterContext(
            patch.dict(sample.PAGES, {sample.URL: fetch(sample.URL)["text"]})
        )
        for include_url in (True, False):
            page.fill("#url", sample.URL)
            self.click("Start audit")
            data = {**offers, **jobs, **prompts}
            if not include_url:
                del data["url"]
            if include_url:
                mixed = {**data, "questions": []}
                page.fill(".handoff textarea", json.dumps(mixed))
                with page.expect_response("**/inputs/plan") as rejected:
                    self.click("Continue")
                self.assertEqual(rejected.value.status, 422)
                page.wait_for_selector("#notice")
                self.assertEqual(
                    json.loads(page.input_value(".handoff textarea")), mixed
                )
            page.fill(".handoff textarea", json.dumps(data))
            with page.expect_response("**/inputs/plan") as sent:
                self.click("Continue")
            self.assertEqual(sent.value.request.post_data_json, {"data": data})
            self.assertEqual(sent.value.status, 202)
            page.wait_for_selector(".slot.waiting")
            self.assertFalse(page.is_visible("#notice"))
            self.assertEqual(page.locator(".slot.waiting").count(), 36)
            self.assertIn(
                "12 wordings → 6 unique questions", page.inner_text(".plan-summary")
            )
            details = page.locator(".question-links")
            self.assertEqual(details.count(), 6)
            first = details.first
            self.assertEqual(first.inner_text(), "2 offers · 2 buyer jobs")
            first.locator("summary").press("Enter")
            links = first.locator("li").all_inner_texts()
            self.assertEqual(len(links), 2)
            self.assertIn("Delphi", links[0])
            self.assertIn("o1 · j1 · p1 · discover", links[0])
            self.assertIn("Venus", links[1])
            self.assertIn("o2 · j2 · p7 · discover", links[1])
            if include_url:
                self.click("New audit")
            else:
                page.set_viewport_size({"width": 320, "height": 700})
                self.assertTrue(
                    page.evaluate("document.body.scrollWidth <= innerWidth")
                )
        self.submit.assert_not_called()
        self.ask.assert_not_called()

    def test_survey_quota_reopens_the_plan_for_a_smaller_submission(self):
        from .test_planning import fetch, outputs

        page = self.page
        self.services.limits["survey"] = 36
        offers, jobs, prompts = outputs()
        for prompt in prompts["prompts"][6:]:
            prompt["text"] += " For an all-day workshop?"
        self.enterContext(
            patch.dict(sample.PAGES, {sample.URL: fetch(sample.URL)["text"]})
        )
        page.fill("#url", sample.URL)
        self.click("Start audit")
        page.fill(".handoff textarea", json.dumps(offers | jobs | prompts))
        self.click("Continue")
        notice = page.inner_text(".step.problem")
        self.assertIn("reserved no survey attempts", notice)
        self.assertIn("Submit a smaller plan", notice)
        self.assertEqual(page.locator(".slot").count(), 0)
        jobs["jobs"] = jobs["jobs"][:1]
        prompts["prompts"] = prompts["prompts"][:6]
        page.fill(".handoff textarea", json.dumps(offers | jobs | prompts))
        self.click("Continue")
        page.wait_for_selector(".slot.waiting")
        self.assertEqual(page.locator(".slot.waiting").count(), 36)
        self.assertEqual(page.locator(".step.problem").count(), 0)
        self.submit.assert_not_called()
        self.ask.assert_not_called()

    def plan(self, quick=False):
        page = self.page
        if quick:
            self.click("Quick")
        page.fill("#url", sample.URL)
        with page.expect_request("**/api/start") as start:
            self.click("Start audit")
        config = start.value.post_data_json["config"]
        if quick:
            self.assertEqual(config["depth"], 1)
            self.assertNotIn("grok", config["providers"])
        else:
            self.assertNotIn("depth", config)
        page.fill(".handoff textarea", json.dumps(sample.plan(None, None)))
        self.click("Continue")
        page.wait_for_selector(".slot.waiting")

    def confirm_batch(self):
        self.page.locator(".batch button").first.click()
        send = self.page.get_by_role("button", name="Submit batch")
        send.wait_for()
        self.assertTrue(send.is_disabled())
        self.submit.assert_not_called()
        self.page.locator("#modal input[type=checkbox]").check()
        send.click()

    def test_receipt_collection_does_not_repeat_submit(self):
        def finish(_key, _provider, receipt, items, *, on_answer, before_request):
            before_request()
            answer = normalize_answer(items[0][0], {"status": "ok", "text": receipt})
            on_answer(answer)
            return [answer]

        self.collect.side_effect = finish
        self.plan(quick=True)
        self.assertIn("8 Olostep credits", self.page.inner_text(".plan-summary"))
        self.confirm_batch()
        self.page.wait_for_selector(".batch:has-text('Receipt receipt-test')")
        self.services.limits["olostep"] = 0
        self.click("Refresh")
        self.page.get_by_text("Read-only access", exact=False).wait_for()
        self.assertEqual(self.page.get_by_role("button", name="Estimate").count(), 0)
        self.page.wait_for_selector(".slot.ok", timeout=12000)
        self.submit.assert_called_once()
        self.collect.assert_called_once()
        self.ask.assert_not_called()
        self.page.locator(".slot.waiting").click()
        self.page.locator("#modal textarea").first.fill("Manual")
        self.click("Save answer")
        with self.page.expect_download() as downloaded:
            self.click("Download handoff JSON")
        payload = json.loads(downloaded.value.path().read_bytes())
        self.assertEqual(set(payload), {"audit_id", "plan", "answers"})
        self.assertEqual(len(payload["answers"]), 2)

    def test_unknown_submission_stops_all_collection(self):
        self.submit.side_effect = ProviderPaused("timeout")
        self.plan(quick=True)
        self.confirm_batch()
        self.page.wait_for_selector(".slot.unknown:disabled")
        self.assertEqual(self.page.locator(".batch button").count(), 0)
        self.collect.assert_not_called()
        self.submit.assert_called_once()

    def test_grok_requires_explicit_confirmation(self):
        self.plan()
        self.page.locator(".slot[aria-label*='Grok']").first.click()
        self.click("Ask Grok API")
        self.ask.assert_not_called()
        with self.page.expect_request("**/grok/*") as sent:
            self.click("Send to Grok")
        self.assertEqual(sent.value.post_data_json, {})
        self.page.wait_for_selector(".slot.ok")
        self.ask.assert_called_once()
        self.submit.assert_not_called()

    def test_disabled_grok_still_accepts_manual_evidence(self):
        self.services.limits["grok"] = 0
        self.plan()
        self.page.locator(".slot[aria-label*='Grok']").first.click()
        self.assertEqual(
            self.page.get_by_role("button", name="Ask Grok API").count(), 0
        )
        self.page.locator("#modal textarea").first.fill("Manually recorded evidence")
        self.click("Save answer")
        self.page.wait_for_selector(".slot.ok")
        self.page.locator(".slot.ok").click()
        self.page.get_by_text("Entered manually", exact=False).wait_for()
        self.ask.assert_not_called()

    def test_unknown_grok_is_locked_after_refresh(self):
        self.ask.side_effect = ProviderPaused("timeout")
        self.plan()
        self.page.locator(".slot[aria-label*='Grok']").first.click()
        self.click("Ask Grok API")
        self.click("Send to Grok")
        self.page.wait_for_selector(".slot.unknown:disabled")
        self.click("Refresh")
        self.page.get_by_text("Unconfirmed request", exact=False).wait_for()
        self.assertEqual(self.page.locator(".slot:enabled").count(), 0)
        self.ask.assert_called_once()

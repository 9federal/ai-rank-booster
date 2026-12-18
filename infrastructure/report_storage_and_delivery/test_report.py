"""The public report is a projection, never a rendering of an operator record."""

import base64
import hashlib
import json
import unittest

from flask import Flask, render_template

from infrastructure.ai_queries import build_attempts, run_attempt
from infrastructure.api import sample
from infrastructure.report_storage_and_delivery import (
    blueprint,
    build_snapshot,
    offline_html,
)


def synthetic_audit():
    page = sample.fetch(sample.URL)
    plan = sample.plan(page, None)
    providers = ["chatgpt_search", "grok", "google_ai_overviews"]
    attempts = build_attempts(plan["questions"], providers, 2)
    answers = [run_attempt(a, sample.QUESTION, sample.reply(a)) for a in attempts]
    rivals = sample.competitors(plan["offer"], answers, None)
    return {
        "audit_id": "private_id",
        "mode": "fixture",
        "status": "partial",
        "page": page,
        "plan": plan,
        "answers": answers,
        "competitors": rivals,
        "pages": [sample.fetch(sample.RIVAL)],
        "report": sample.report(plan, answers, rivals, [], None),
    }


class PublicSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.audit = synthetic_audit()

    def test_only_selected_evidence_and_fully_supported_actions_are_visible(self):
        self.audit["plan"]["questions"].append({"id": "q2", "text": "hidden question"})
        self.audit["answers"][0]["question_id"] = "q2"
        one = build_snapshot(self.audit, ["a2"])
        self.assertEqual(one["report"]["coverage"], self.audit["report"]["coverage"])
        self.assertEqual(one["report"]["metrics"], self.audit["report"]["metrics"])
        self.assertEqual(one["report"]["actions"], [])
        self.assertEqual(one["questions"], [{"id": "q1", "text": sample.QUESTION}])
        self.assertEqual([a["id"] for a in one["answers"]], ["a2"])
        self.assertNotIn("hidden question", json.dumps(one))
        selected = build_snapshot(self.audit, ["a2", "a3"])
        self.assertEqual(selected["report"]["actions"][0]["answer_ids"], ["a2", "a3"])
        summary = build_snapshot(self.audit, [])
        self.assertEqual(summary["questions"], [])
        self.assertEqual(summary["answers"], [])
        self.assertEqual(summary["report"]["actions"], [])

    def test_reject_invalid_publication_requests(self):
        for selection in (None, "a1", ["missing"], [{}], ["a1", "a1"]):
            with self.assertRaises(ValueError):
                build_snapshot(self.audit, selection)
        with self.assertRaises(ValueError):
            build_snapshot(self.audit | {"status": "running"}, [])
        self.audit["report"]["actions"][0]["action"] = {"private": "leak"}
        with self.assertRaises(ValueError):
            build_snapshot(self.audit, ["a2", "a3"])

    def test_nested_extras_and_error_bodies_stay_private(self):
        audit = self.audit
        audit["answers"][3]["text"] = "private_provider_error"
        audit["answers"][3]["sources"] = [{"url": sample.URL + "/private_error"}]
        for record in (
            audit,
            audit["plan"],
            audit["plan"]["offer"],
            audit["plan"]["questions"][0],
            audit["answers"][1],
            audit["answers"][1]["sources"][0],
            audit["competitors"][0],
            audit["report"],
            audit["report"]["metrics"][0],
            audit["report"]["comparison"][0],
            audit["report"]["coverage"],
            audit["report"]["actions"][0],
        ):
            record["extra"] = "private_payload"
        view = build_snapshot(audit, ["a2", "a3", "a4"])
        raw = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("private_", raw)
        self.assertNotIn("audit_id", raw)
        self.assertNotIn(audit["page"]["text"], raw)
        self.assertNotIn(audit["pages"][0]["text"], raw)
        self.assertNotIn(audit["answers"][0]["text"], raw)
        audit["report"]["comparison"][0]["features"].append("later")
        audit["report"]["actions"][0]["answer_ids"].append("later")
        self.assertNotIn("later", json.dumps(view))

    def test_only_public_https_links_without_query_strings_or_fragments(self):
        audit = self.audit
        answer = audit["answers"][1]
        answer["sources"] = [
            {"url": "javascript:alert(1)", "title": "unsafe title"},
            {"url": "https://127.0.0.1/", "title": "internal"},
            {"url": "http://insecure.example/", "title": "http"},
            {"url": "https://user:pw@safe.example/", "title": "unsafe login"},
            {
                "url": "https://safe.example/docs?signature=private#hidden",
                "title": "Details",
            },
        ]
        answer["text"] = (
            "Read [this](https://site.example/info?ref=private#hidden) Bearer abcsecret"
        )
        audit["plan"]["offer"]["url"] += "?auth=private"
        audit["report"]["actions"][0]["target_url"] += "?auth=private"
        audit["competitors"][0]["url"] += "#hidden"
        view = build_snapshot(audit, ["a2", "a3"])
        self.assertEqual(
            view["answers"][0]["sources"],
            [{"url": "https://safe.example/docs", "title": "Details"}],
        )
        self.assertIn("[this](https://site.example/info)", view["answers"][0]["text"])
        for secret in ("private", "hidden", "abcsecret"):
            self.assertNotIn(secret, json.dumps(view))

    def test_html_escapes_text_and_matches_evidence_links(self):
        audit = self.audit
        audit["answers"][1]["text"] = '<script>alert("untrusted")</script>'
        audit["answers"][1]["origin"] = "manual"
        audit["answers"][2]["origin"] = "olostep"
        audit["report"]["comparison"][0]["features"] = ["<img src=x>"]
        audit["report"]["metrics"].reverse()
        snapshot = build_snapshot(audit, ["a2", "a3"])
        app = Flask(__name__)
        app.register_blueprint(blueprint)
        with app.test_request_context():
            html = render_template("report.html", snapshot=snapshot)
        self.assertIn('<html lang="en">', html)
        self.assertIn("Demo · Fictional data", html)
        self.assertIn("Entered manually", html)
        self.assertIn("Via Olostep", html)
        self.assertIn("Partial results", html)
        self.assertIn('aria-label="Kursraum recommendation rate"', html)
        self.assertIn('data-label="Price"', html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;img src=x&gt;", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("style=", html)
        self.assertIn('href="#answer-a2"', html)
        self.assertIn('id="answer-a2"', html)
        self.assertNotIn("answer-a1", html)
        self.assertIn("50%", html)
        self.assertIn("75%", html)
        self.assertEqual(snapshot["report"]["metrics"][0]["brand"], "Kursraum")
        self.assertIn('href="/report-assets/report.css"', html)
        with app.test_client().get("/report-assets/report.css") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "text/css")

    def test_common_credentials_are_removed_even_inside_quoted_text(self):
        examples = [
            '{"password":"DEMO_PRIVATE_123"}',
            "{'api_key': 'DEMO PRIVATE 123'}",
            r'{"accessToken":"with \"quotes\" DEMO PRIVATE"}',
            "Authorization: Bearer DEMO_PRIVATE_123",
            "refresh-token=DEMO_PRIVATE_123",
            "Bearer DEMO_PRIVATE_123",
        ]
        for value in examples:
            with self.subTest(value=value):
                self.audit["answers"][0]["text"] = "Before " + value + " After"
                view = build_snapshot(self.audit, ["a1"])
                self.assertEqual(
                    view["answers"][0]["text"],
                    "Before [redacted] After"
                    if not value.startswith("{")
                    else "Before {[redacted]} After",
                )

    def test_english_report_formats_fractional_rates_and_single_answers(self):
        snapshot = build_snapshot(self.audit, [])
        app = Flask(__name__)
        app.register_blueprint(blueprint)
        with app.app_context():
            snapshot["report"]["coverage"]["ok"] = 3
            html = offline_html(snapshot)
            self.assertIn("66.7%", html)
            self.assertIn("The owner shared only the summary.", html)
            snapshot["report"]["coverage"].update(ok=1, planned=1)
            snapshot["report"]["metrics"] = [
                dict(snapshot["report"]["metrics"][0], recommended=1)
            ]
            html = offline_html(snapshot)
            self.assertIn("1 usable answer from 1 attempt</strong>", html)
            self.assertIn("Recommended in 1 of 1 usable answer</p>", html)

    def test_offline_document_inlines_only_local_styles_and_uses_same_projection(self):
        self.audit["answers"][1]["text"] = '</style><script>alert("untrusted")</script>'
        snapshot = build_snapshot(self.audit, ["a2", "a3"])
        app = Flask(__name__)
        app.register_blueprint(blueprint)
        # A local export has no request URL, operator session or running server.
        with app.app_context():
            document = offline_html(snapshot)
        with app.test_request_context():
            online = render_template("report.html", snapshot=snapshot)
        self.assertEqual(document.split("<body>")[1], online.split("<body>")[1])
        self.assertIn('href="#answer-a2"', document)
        self.assertIn("&lt;script&gt;", document)
        self.assertNotIn("private_id", document)
        self.assertNotIn(self.audit["answers"][0]["text"], document)
        for marker in (
            "<link",
            "/report-assets",
            "<script",
            "<img",
            "<iframe",
            "url(",
            "@import",
        ):
            self.assertNotIn(marker, document.lower())
        css = document.split("<style>")[1].split("</style>")[0]
        self.assertIn("@media print", css)
        digest = base64.b64encode(hashlib.sha256(css.encode("utf-8")).digest()).decode(
            "ascii"
        )
        self.assertIn(f"default-src 'none'; style-src 'sha256-{digest}'", document)

    def test_long_text_keeps_distinct_links_without_parameters(self):
        prefix = "A-" * 30000
        urls = " ".join(f"https://site.example/{i}?sig=hidden" for i in range(100))
        self.audit["answers"][0]["text"] = prefix + " " + urls
        text = build_snapshot(self.audit, ["a1"])["answers"][0]["text"]
        self.assertTrue(text.startswith(prefix))
        self.assertEqual(text.count("https://site.example/"), 100)
        self.assertNotIn("hidden", text)

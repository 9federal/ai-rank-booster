"""The demo is a synthetic run, isolated from the operator even on a live laptop."""

import re
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from infrastructure.api import sample, sample_budget
from infrastructure.api.check_contract import example
from infrastructure.api.runner import Services
from infrastructure.api.test_workflow import ORIGIN, ApiCase
from infrastructure.deployment.demo import standalone


class DemoTest(unittest.TestCase):
    def test_committed_demo_is_reproducible_offline(self):
        with (
            patch("socket.getaddrinfo") as dns,
            patch("socket.socket.connect") as connect,
            patch("subprocess.Popen") as popen,
        ):
            html = standalone()
        dns.assert_not_called()
        connect.assert_not_called()
        popen.assert_not_called()
        path = Path(__file__).resolve().parents[1] / "demo.html"
        self.assertEqual(html, path.read_text(encoding="utf-8"))
        self.assertIn('lang="en"', html)
        self.assertIn("Fictional data", html)
        self.assertNotRegex(html, r"<script|<link|<iframe|<img|url\(|@import")
        ids = re.findall(r' id="([^"]+)"', html)
        self.assertEqual(len(ids), len(set(ids)))
        for href in re.findall(r'href="([^"]+)"', html):
            self.assertTrue(href.startswith("#"))
            self.assertIn(href[1:], ids)

    def test_two_questions_same_pages_different_rankings(self):
        time, budget = example(), example(sample_budget)
        self.assertEqual(time["page"], budget["page"])
        self.assertEqual(time["pages"], budget["pages"])
        self.assertNotEqual(sample.QUESTION, sample_budget.QUESTION)
        for audit, expected in ((time, [2, 3]), (budget, [4, 0])):
            metrics = audit["report"]["metrics"]
            self.assertEqual([m["recommended"] for m in metrics], expected)
            self.assertEqual(audit["report"]["coverage"]["ok"], 4)
            self.assertEqual(len(audit["attempts"]), 6)
            self.assertTrue(all(a["origin"] == "fixture" for a in audit["answers"]))
            for metric in metrics:
                name = metric["brand"]
                self.assertEqual(
                    metric["mentioned"],
                    sum(name in (a["text"] or "") for a in audit["answers"]),
                )
                self.assertEqual(
                    metric["cited"],
                    sum(
                        any(s["title"] == name for s in a["sources"])
                        for a in audit["answers"]
                    ),
                )


class DemoRouteTest(ApiCase):
    def test_anonymous_demo_is_separate_from_private_work(self):
        forbidden = Mock(side_effect=AssertionError("operator services used"))
        self.setup_app(
            Services(fetch=forbidden, generate=forbidden, business=forbidden)
        )
        reader = self.app.test_client()
        self.assertIn(b'href="/demo"', reader.get("/", base_url=ORIGIN).data)
        res = reader.get("/demo", base_url=ORIGIN)
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        for question in (sample.QUESTION, sample_budget.QUESTION):
            self.assertIn(question, html)
        self.assertIn("script-src 'none'", res.headers["Content-Security-Policy"])
        self.assertNotIn("Set-Cookie", res.headers)
        self.assertEqual(reader.get("/api/audits", base_url=ORIGIN).status_code, 401)
        self.assertFalse(self.db.recent())
        self.assertEqual(self.db.usage(), {})
        forbidden.assert_not_called()

    def test_demo_disabled_on_public_report_server(self):
        host = "https://demo.example"
        self.setup_app(Services(), host)
        reader = self.app.test_client()
        self.assertNotIn(b'href="/demo"', reader.get("/", base_url=host).data)
        self.assertEqual(reader.get("/demo", base_url=host).status_code, 404)

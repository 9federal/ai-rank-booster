"""Synthetic GEO examples only. No account or network access."""

import json
import unittest
from unittest.mock import patch
from urllib.parse import quote

from infrastructure.ai_queries import ProviderPaused
from infrastructure.integrations import olostep
from infrastructure.integrations import research_olostep as geo

QUESTION = "Which cafés have tables for 4 + accessible toilets?"
CITED = {"url": "https://guide.example/cafe#tables", "title": "Guide"}
UNCITED = {"url": "https://ad.example/", "cited": False}


def attempt(provider):
    return {"id": "a1", "question_id": "q1", "provider": provider, "repeat": 1}


class GEO(unittest.TestCase):
    def setUp(self):
        mock = patch.object(olostep, "_request")
        self.request = mock.start()
        self.addCleanup(mock.stop)

    def retrieve(self, provider, **fields):
        raw = json.dumps(fields, ensure_ascii=False)
        self.request.return_value = {"json_content": raw}
        result, retained = geo.retrieve(
            "test", attempt(provider), QUESTION, {"a1": "item1"}
        )
        self.assertEqual(raw, retained)
        return result

    def test_six_parsers_preserve_exact_words_and_citations(self):
        for provider in geo.PROVIDERS:
            with self.subTest(provider=provider):
                payload = geo.prepare(provider, "AT", [(attempt(provider), QUESTION)])
                self.assertEqual(payload["country"], "AT")
                self.assertFalse(payload["webhook"])
                submitted = payload["items"][0]["url"]
                self.assertEqual(
                    submitted,
                    geo.ENGINES[provider][1] + "?q=" + quote(QUESTION, safe=""),
                )
                fields = {
                    "url": submitted,
                    "prompt": QUESTION,
                    "answer_markdown": " Raw **answer**\n",
                    "sources": [{**CITED, "cited": True}, UNCITED],
                    "ads": [UNCITED],
                    "organic_results": [{"link": "https://uncited.example/"}],
                }
                if provider in ("perplexity", "gemini"):
                    fields.update(
                        url=geo.ENGINES[provider][1]
                        + ("app/123" if provider == "gemini" else "search/123"),
                        sources=[{"url": CITED["url"], "label": "Guide"}, UNCITED],
                    )
                if provider == "chatgpt_search":
                    fields.update(web_searched=True, inline_references=[CITED])
                answer = self.retrieve(provider, **fields)
                self.assertEqual(answer["provider"], provider)
                self.assertEqual(answer["status"], "ok")
                self.assertEqual(answer["text"], fields["answer_markdown"])
                self.assertEqual(answer["sources"], [CITED])

    def test_search_and_absence_require_evidence(self):
        answer = self.retrieve("chatgpt_search", answer_markdown="Response")
        self.assertEqual(answer["error_code"], "search_unconfirmed")
        blank = {"answer_markdown": "", "sources": [], "text_blocks": []}
        answer = self.retrieve("google_ai_overviews", **blank)
        self.assertEqual(answer["status"], "error")
        answer = self.retrieve(
            "google_ai_overviews",
            **blank,
            organic_results=[{"link": "https://example.org/"}],
        )
        self.assertEqual(answer["status"], "no_overview")
        for provider in ("google_ai_mode", "microsoft_copilot"):
            answer = self.retrieve(
                provider, answer_markdown="Response", sources=[CITED, UNCITED]
            )
            self.assertEqual(answer["sources"], [])
        answer = self.retrieve(
            "gemini", answer_markdown="Response", sources=[CITED], links_attached=False
        )
        self.assertEqual(answer["sources"], [])

    def test_reject_foreign_receipts_prompts_and_unsafe_sources(self):
        for provider in geo.PROVIDERS:
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.retrieve(provider, prompt="Other", answer_markdown="Response")
        result = self.retrieve(
            "perplexity",
            answer_markdown="Response",
            sources=[{"url": "http://localhost/"}],
        )
        self.assertEqual(result["status"], "error")
        self.request.return_value = {
            "id": "other",
            "parser": geo.ENGINES["gemini"][0],
            "status": "completed",
            "total_urls": 1,
        }
        with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
            geo.lookup(
                "test", "receipt", "gemini", "AT", [(attempt("gemini"), QUESTION)]
            )
        self.request.return_value.update(id="receipt", batch_parser="other")
        with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
            geo.lookup(
                "test", "receipt", "gemini", "AT", [(attempt("gemini"), QUESTION)]
            )
        with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
            self.retrieve(
                "gemini", prompt=QUESTION, url="https://gemini.google.com/?q=wrong"
            )

    def test_lot_mismatch_lack_of_permission_and_paid_plans_block(self):
        info = {
            "credits": 1000500,
            "active_subscription": {"id": "SUB_BASE"},
            "allow_usage": True,
            "breakdown": [
                {
                    "remaining_units": 1000000,
                    "allocated_units": 1000000,
                    "expiry_date": 12345,
                }
            ],
        }
        self.request.return_value = info
        self.assertEqual(geo.promotional_balance("test", 12345), 1000000)
        for override in (
            {"active_subscription": {"id": "SUB_PRO"}},
            {"allow_usage": False},
            {"credits": True},
            {"credits": 999999},
            {"breakdown": []},
            {"breakdown": info["breakdown"] * 2},
        ):
            self.request.return_value = {**info, **override}
            with self.assertRaises(ProviderPaused):
                geo.promotional_balance("test", 12345)
        for call in self.request.call_args_list:
            self.assertEqual(call.args, ("test", olostep._BALANCE))

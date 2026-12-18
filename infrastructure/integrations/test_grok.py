"""Synthetic Grok API traffic only."""

import io
import json
import unittest
from unittest.mock import Mock, patch

from infrastructure.ai_queries import ProviderPaused, run_attempt
from infrastructure.integrations import grok

KEY = "local-test-value"
QUESTION = "  Evening AI classes in a café near Wien?  "
ATTEMPT = {"id": "a1", "question_id": "q1", "provider": "grok", "repeat": 1}
URL = "https://studio.example/workshop#prices"


def block(text="A café nearby. ", url=URL):
    inline = f"[[1]]({url})"
    return {
        "type": "output_text",
        "text": text + inline,
        "annotations": [
            {
                "type": "url_citation",
                "title": "1",
                "url": url,
                "start_index": len(text),
                "end_index": len(text + inline),
            }
        ],
    }


def reply(*content):
    return {
        "status": "completed",
        "citations": ["https://uncited.example/"],
        "output": [
            {"type": "reasoning", "summary": "Private"},
            {"type": "web_search_call", "status": "completed"},
            {
                "role": "assistant",
                "type": "message",
                "status": "completed",
                "content": list(content),
            },
        ],
    }


class GrokTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(grok.ssl, "create_default_context"))
        self.clock = self.enterContext(patch.object(grok.time, "time", return_value=10))
        self.connect = self.enterContext(
            patch.object(grok.http.client, "HTTPSConnection")
        )
        self.http = self.connect.return_value

    def respond(self, obj, status=200):
        body = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        response = io.BytesIO(body)
        response.status = status
        self.http.getresponse.return_value = response

    def ask(self, **kwargs):
        return run_attempt(
            ATTEMPT,
            QUESTION,
            lambda q: grok.ask(KEY, q, verified_until=20, **kwargs),
        )

    def test_only_the_original_question_is_sent_once_to_the_fixed_api(self):
        first, second = block(), block("\nSee also ")
        self.respond(reply(first, second))
        guard = Mock()
        answer = self.ask(before_request=guard)
        guard.assert_called_once_with()
        self.connect.assert_called_once()
        self.assertEqual(self.connect.call_args.args, ("api.grok.com",))
        self.assertGreater(self.connect.call_args.kwargs["timeout"], 0)
        self.http.request.assert_called_once()
        request = self.http.request.call_args
        self.assertEqual(request.args, ("POST", "/v1/responses"))
        self.assertEqual(request.kwargs["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(
            json.loads(request.kwargs["body"]),
            {
                "model": grok.MODEL,
                "input": [{"role": "user", "content": QUESTION}],
                "tools": [{"type": "web_search"}],
                "max_turns": 2,
                "parallel_tool_calls": False,
                "max_output_tokens": 2048,
                "store": False,
            },
        )
        self.assertEqual(
            answer,
            {
                **ATTEMPT,
                "status": "ok",
                "text": first["text"] + second["text"],
                "sources": [{"url": URL, "title": "1"}],
            },
        )
        self.http.close.assert_called_once()

    def test_unused_unpositioned_mismatched_and_unsafe_links_are_excluded(self):
        content = block()
        ref = content["annotations"][0]
        content["annotations"] = [
            {"type": "url_citation", "url": URL},
            {**ref, "start_index": True},
            {**ref, "end_index": -1},
            {**ref, "url": "https://different.example"},
        ]
        self.respond(reply(content, block(url="https://127.0.0.1/")))
        answer = self.ask()
        self.assertEqual(answer["status"], "ok")
        self.assertEqual(answer["sources"], [])

    def test_requires_a_completed_search_even_when_citations_are_present(self):
        for status in ("failed", "in_progress", None):
            data = reply(block())
            data["output"][1]["status"] = status
            self.respond(data)
            answer = self.ask()
            self.assertEqual(answer["status"], "error")
            self.assertEqual(answer["error_code"], "search_unconfirmed")
            self.assertEqual(answer["text"], block()["text"])

    def test_empty_incomplete_and_oversized_answers_are_not_usable(self):
        for data, reason in (
            (reply(), "empty_answer"),
            ({**reply(block()), "status": "incomplete"}, "incomplete_answer"),
            (reply(block("x" * 64001)), "invalid_answer"),
        ):
            self.respond(data)
            self.assertEqual(self.ask()["error_code"], reason)

    def test_disabled_expired_or_invalid_configuration_blocks_network(self):
        with self.assertRaises(grok.SubmissionBlocked):
            grok.ask(KEY, QUESTION)
        for until in (10, 9, True, 20.0, "20", None):
            with self.assertRaisesRegex(grok.SubmissionBlocked, "billing_unverified"):
                grok.ask(KEY, QUESTION, verified_until=until)
        for key in ("", "value\r\nheader", None, "a" * 513):
            with self.assertRaisesRegex(grok.SubmissionBlocked, "unauthorized"):
                grok.ask(key, QUESTION, verified_until=20)
        with self.assertRaises(ValueError):
            grok.ask(KEY, " ", verified_until=20)
        self.connect.assert_not_called()

    def test_stop_or_expiry_during_preflight_prevents_dispatch(self):
        guard = Mock(side_effect=ProviderPaused("operator_stop"))
        with self.assertRaisesRegex(grok.SubmissionBlocked, "operator_stop"):
            self.ask(before_request=guard)
        self.clock.side_effect = [10, 20]
        with self.assertRaisesRegex(grok.SubmissionBlocked, "billing_unverified"):
            self.ask()
        self.http.request.assert_not_called()

    def test_no_redirects_retries_or_provider_error_details(self):
        for status, code in (
            (307, "provider_error"),
            (401, "unauthorized"),
            (402, "quota_exceeded"),
            (403, "unauthorized"),
            (429, "rate_limited"),
            (500, "provider_error"),
        ):
            self.http.reset_mock()
            self.respond({"private": KEY}, status)
            with self.assertRaises(ProviderPaused) as caught:
                self.ask()
            self.assertNotIsInstance(caught.exception, grok.SubmissionBlocked)
            self.assertEqual(str(caught.exception), code)
            self.http.request.assert_called_once()
            self.http.close.assert_called_once()

    def test_timeout_and_disconnect_are_ambiguous_never_retried(self):
        for error, code in (
            (TimeoutError(KEY), "timeout"),
            (OSError(KEY), "network_error"),
            (grok.http.client.HTTPException(KEY), "network_error"),
        ):
            self.http.reset_mock()
            self.http.getresponse.side_effect = error
            with self.assertRaises(ProviderPaused) as caught:
                self.ask()
            self.assertNotIsInstance(caught.exception, grok.SubmissionBlocked)
            self.assertEqual(str(caught.exception), code)
            self.http.request.assert_called_once()
            self.http.close.assert_called_once()

    def test_slow_stream_stops_at_deadline(self):
        self.respond(reply(block()))
        with (
            patch.object(grok.time, "monotonic", side_effect=[0, 100]),
            self.assertRaisesRegex(ProviderPaused, "timeout"),
        ):
            self.ask()
        self.http.request.assert_called_once()

    def test_corrupt_or_unexpected_responses_pause_without_leaking_content(self):
        echoed = block()
        echoed["annotations"][0]["title"] = KEY
        for data in (
            b"bad-json",
            b"x" * (grok._MAX_BYTES + 1),
            [],
            {"error": KEY},
            reply(block(KEY)),
            reply(echoed),
            {"status": "in_progress"},
            {"status": "completed", "output": [False]},
            reply({"type": "output_text", "text": None}),
            reply({**block(), "annotations": [KEY]}),
        ):
            self.respond(data)
            with self.assertRaisesRegex(ProviderPaused, "^invalid_response$"):
                self.ask()

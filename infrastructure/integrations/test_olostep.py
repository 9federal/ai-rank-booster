"""Synthetic HTTP exchanges only. No account or network access."""

import io
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

from infrastructure.ai_queries import ProviderPaused, build_attempts
from infrastructure.integrations import olostep

GPT = "chatgpt_search"
AIO = "google_ai_overviews"
FREE = {"allow_usage": True, "credits": 10, "active_subscription": {"id": "SUB_BASE"}}
PROMPTS = ["Evening AI classes? 18:00 + practice & café", "Workshops nearby?"]
QUERIES = [{"id": f"q{i}", "text": text} for i, text in enumerate(PROMPTS)]
PARSER = {GPT: "@olostep/chatgpt-results", AIO: "@olostep/google-ai-overview-results"}
BASE = {GPT: "https://chatgpt.com/?q=", AIO: "https://www.google.com/search?q="}


def items(provider=GPT):
    return list(zip(build_attempts(QUERIES, [provider], 1), PROMPTS))


def info(provider=GPT, status="completed"):
    return {
        "id": "batch_1",
        "total_urls": 2,
        "status": status,
        "parser": PARSER[provider],
    }


def rows(provider=GPT, indices=(1, 0), status="completed"):
    return {
        "batch_id": "batch_1",
        "status": status,
        "items": [
            {
                "custom_id": f"a{i + 1}",
                "url": BASE[provider] + quote(PROMPTS[i], safe=""),
                **({"retrieve_id": f"ret_{i}"} if status == "completed" else {}),
            }
            for i in indices
        ],
    }


def retrieve(**data):
    return {"json_content": json.dumps(data)}


class OlostepTest(unittest.TestCase):
    def setUp(self):
        context = patch.object(olostep.ssl, "create_default_context")
        context.start()
        self.addCleanup(context.stop)
        patcher = patch.object(olostep.http.client, "HTTPSConnection")
        self.connection = patcher.start()
        self.addCleanup(patcher.stop)
        self.http = self.connection.return_value
        self.key = "local-test-value"

    def respond(self, *messages):
        def fake(msg):
            if isinstance(msg, Exception):
                return msg
            body = msg if isinstance(msg, bytes) else json.dumps(msg).encode()
            response = io.BytesIO(body)
            response.status = msg if type(msg) is int else 200
            return response

        self.http.getresponse.side_effect = [fake(msg) for msg in messages]

    def collect(self, provider=GPT, **kwargs):
        return olostep.collect(self.key, provider, "batch_1", items(provider), **kwargs)

    def test_live_geo_list_id_and_legacy_id_have_to_agree(self):
        page = rows(status="failed")
        page["id"] = page.pop("batch_id")
        page["object"] = "batch"
        done = {**page, "status": "completed", "items": []}
        self.respond(info(), done, page)
        self.assertEqual([a["error_code"] for a in self.collect()], ["item_failed"] * 2)
        for invalid in (
            {**done, "batch_id": "wrong"},
            {**done, "batch_id": "batch_1", "id": "wrong"},
            {**done, "id": None},
            {k: v for k, v in done.items() if k != "id"},
        ):
            self.respond(info(), invalid)
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.collect()

    def test_minimum_balance_can_only_raise_the_batch_requirement(self):
        for value in (True, -1, 0.5):
            with self.assertRaisesRegex(ValueError, "invalid_minimum_credits"):
                olostep.submit(self.key, GPT, items(), minimum_credits=value)
        self.http.request.assert_not_called()
        for minimum, balance in ((11, 10), (1, 9)):
            self.respond({**FREE, "credits": balance})
            with self.assertRaisesRegex(olostep.SubmissionBlocked, "quota_exceeded"):
                olostep.submit(self.key, GPT, items(), minimum_credits=minimum)
        self.assertEqual(
            [call.args[0] for call in self.http.request.call_args_list], ["GET", "GET"]
        )

    def test_parser_alias_must_match_the_reserved_engine(self):
        pending = info(status="in_progress")
        pending["batch_parser"] = pending.pop("parser")
        self.respond(pending)
        self.assertIsNone(self.collect())
        for invalid in (
            {**pending, "parser": PARSER[AIO]},
            {**pending, "batch_parser": PARSER[AIO], "parser": PARSER[GPT]},
            {k: v for k, v in pending.items() if k != "batch_parser"},
        ):
            self.respond(invalid)
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.collect()

    def test_retrieval_allows_large_traces_but_only_saves_the_answer(self):
        self.respond(
            info(),
            rows(),
            retrieve(
                answer_markdown="First",
                web_searched=True,
                raw_response="x" * olostep._MAX_BYTES,
            ),
            retrieve(answer_markdown="Second", web_searched=True),
        )
        results = self.collect()
        self.assertEqual([a["text"] for a in results], ["First", "Second"])
        self.assertNotIn("raw_response", results[0])

    def test_damaged_retrieval_is_an_item_error_after_mapping_validation(self):
        for invalid in (
            b"x" * (olostep._MAX_RETRIEVE_BYTES + 1),
            {"json_content": "{"},
            {"size_exceeded": True, "json_hosted_url": "https://other.example/"},
            {"success": False, **retrieve(answer_markdown="Ignore", web_searched=True)},
        ):
            self.respond(
                info(),
                rows(),
                invalid,
                retrieve(answer_markdown="Second", web_searched=True),
            )
            callback = Mock()
            results = self.collect(on_answer=callback)
            self.assertEqual(results[0]["error_code"], "invalid_response")
            self.assertIsNone(results[0]["text"])
            self.assertEqual(results[1]["text"], "Second")
            self.assertEqual(callback.call_count, 2)
        self.assertEqual(self.http.request.call_count, 16)
        self.assertTrue(
            all(c.args[0] == "GET" for c in self.http.request.call_args_list)
        )

    def test_submit_checks_free_balance_then_dispatches_once(self):
        self.assertEqual(olostep.credits(GPT, 12), 60)
        self.assertEqual(olostep.credits(AIO, 12), 36)
        self.respond(FREE, info())
        group = items()
        group[0][0]["offer"] = "private"
        guard = Mock()
        self.assertEqual(
            olostep.submit(self.key, GPT, group, country="AT", before_request=guard),
            "batch_1",
        )
        self.assertEqual(guard.call_count, 2)
        self.assertEqual(
            {call.args[0] for call in self.connection.call_args_list},
            {"api.olostep.com"},
        )
        balance, dispatch = self.http.request.call_args_list
        self.assertEqual(balance.args, ("GET", "/user/credits/info"))
        self.assertEqual(dispatch.args, ("POST", "/v1/batches"))
        self.assertEqual(
            dispatch.kwargs["headers"]["Authorization"], f"Bearer {self.key}"
        )
        self.assertEqual(
            json.loads(dispatch.kwargs["body"]),
            {
                "parser": {"id": PARSER[GPT]},
                "country": "AT",
                "webhook": False,
                "items": [
                    {"custom_id": f"a{i + 1}", "url": BASE[GPT] + quote(text, safe="")}
                    for i, text in enumerate(PROMPTS)
                ],
            },
        )

    def test_unknown_billing_paid_plan_or_insufficient_credit_blocks_post(self):
        for data in (
            {},
            {**FREE, "active_subscription": {"id": "SUB_PRO"}},
            {**FREE, "allow_usage": False},
            {**FREE, "credits": 9},
            {**FREE, "credits": True},
        ):
            with self.subTest(data=data), self.assertRaises(olostep.SubmissionBlocked):
                self.respond(data)
                olostep.submit(self.key, GPT, items())
        self.assertEqual(
            [x.args[0] for x in self.http.request.call_args_list], ["GET"] * 5
        )

    def test_operator_can_stop_between_balance_and_post(self):
        self.respond(FREE)
        guard = Mock(side_effect=[None, ProviderPaused("stopped")])
        with self.assertRaisesRegex(olostep.SubmissionBlocked, "stopped"):
            olostep.submit(self.key, GPT, items(), before_request=guard)
        self.http.request.assert_called_once()
        self.assertEqual(self.http.request.call_args.args[0], "GET")

    def test_rejects_mixed_batches_and_unsupported_services_before_http(self):
        first, second = items()
        mixed = (dict(second[0], repeat=2), second[1])
        for provider, group in (
            ("grok", items("grok")),
            (AIO, items()),
            (GPT, [first, mixed]),
            (GPT, [first, first]),
            (GPT, [(first[0], second[1]), second]),
            (GPT, []),
        ):
            with self.subTest(group=group), self.assertRaises(ValueError):
                olostep.submit(self.key, provider, group)
        with self.assertRaises(ProviderPaused):
            olostep.collect(self.key, GPT, "../elsewhere", items())
        self.http.request.assert_not_called()

    def test_preflight_timeout_is_unambiguously_blocked(self):
        self.respond(TimeoutError())
        with self.assertRaisesRegex(olostep.SubmissionBlocked, "^timeout$"):
            olostep.submit(self.key, GPT, items())
        self.respond(FREE)
        with self.assertRaisesRegex(olostep.SubmissionBlocked, "^timeout$"):
            olostep.submit(
                self.key,
                GPT,
                items(),
                before_request=Mock(side_effect=[None, TimeoutError()]),
            )
        self.assertEqual(
            [x.args[0] for x in self.http.request.call_args_list], ["GET", "GET"]
        )

    def test_uncertain_post_timeout_is_not_replayed(self):
        self.respond(FREE, TimeoutError("do not expose"))
        with self.assertRaisesRegex(ProviderPaused, "^timeout$") as caught:
            olostep.submit(self.key, GPT, items())
        self.assertNotIsInstance(caught.exception, olostep.SubmissionBlocked)
        self.assertEqual(self.http.request.call_count, 2)

    def test_unreadable_post_receipt_is_an_unknown_outcome(self):
        self.respond(FREE, {})
        with self.assertRaisesRegex(ProviderPaused, "^invalid_response$") as caught:
            olostep.submit(self.key, GPT, items())
        self.assertNotIsInstance(caught.exception, olostep.SubmissionBlocked)
        self.assertEqual(self.http.request.call_count, 2)

    def test_read_only_collection_does_not_poll_or_follow_redirects(self):
        self.respond(info(status="in_progress"))
        self.assertIsNone(self.collect())
        for status, code in (
            (302, "provider_error"),
            (401, "unauthorized"),
            (402, "quota_exceeded"),
            (429, "rate_limited"),
            (503, "provider_error"),
            (OSError("internal"), "network_error"),
            (b"{", "invalid_response"),
            (b"x" * (olostep._MAX_BYTES + 1), "invalid_response"),
        ):
            with self.assertRaisesRegex(ProviderPaused, f"^{code}$"):
                self.respond(status)
                self.collect()
        self.assertEqual(
            [x.args[0] for x in self.http.request.call_args_list], ["GET"] * 9
        )

    def test_reordered_pages_citations_and_failed_search_confirmation(self):
        quoted = {"url": "https://shop.example/#start", "title": "Offer"}
        self.respond(
            info(),
            {**rows(indices=[1]), "cursor": 2},
            rows(indices=[0]),
            retrieve(
                prompt=PROMPTS[0],
                answer_markdown="**Offer**\n",
                web_searched=True,
                sources=[
                    {**quoted, "cited": True},
                    {"url": "https://not-cited.example/", "cited": False},
                ],
                inline_references=[
                    {"url": quoted["url"], "text": quoted["title"]},
                    {"url": "https://excluded.example/", "cited": False},
                ],
                ads=[{"url": "https://ad.example/"}],
            ),
            retrieve(
                prompt=PROMPTS[1], answer_markdown="No web search.", web_searched=False
            ),
        )
        recorded, guard = [], Mock()
        results = self.collect(on_answer=recorded.append, before_request=guard)
        self.assertEqual(recorded, results)
        self.assertEqual(guard.call_count, 5)
        self.assertIn("cursor=2", self.http.request.call_args_list[2].args[1])
        self.assertEqual(
            results[0],
            {
                **items()[0][0],
                "status": "ok",
                "text": "**Offer**\n",
                "sources": [quoted],
            },
        )
        self.assertEqual(results[1]["status"], "error")
        self.assertEqual(results[1]["error_code"], "search_unconfirmed")
        self.assertEqual(results[1]["text"], "No web search.")

    def test_google_overview_is_distinct_from_organic_results(self):
        organic = [{"link": "https://organic.example/"}]
        source = {"url": "https://cited.example/", "title": "Cited"}
        self.respond(
            info(AIO),
            rows(AIO),
            retrieve(
                answer_markdown="", sources=[], text_blocks=[], organic_results=organic
            ),
            retrieve(
                answer_markdown="Overview",
                sources=[
                    source,
                    {"url": "https://excluded.example/", "cited": "true"},
                ],
                organic_results=organic,
            ),
        )
        empty, found = self.collect(AIO)
        self.assertEqual(empty["status"], "no_overview")
        self.assertEqual(empty["sources"], [])
        self.assertEqual(found["status"], "ok")
        self.assertEqual(found["sources"], [source])

    def test_google_incomplete_response_and_failed_row_are_errors(self):
        self.respond(
            info(AIO),
            rows(AIO, [0]),
            rows(AIO, [1], "failed"),
            retrieve(answer_markdown=""),
        )
        results = self.collect(AIO)
        self.assertEqual(
            [a["error_code"] for a in results], ["empty_answer", "item_failed"]
        )
        self.assertEqual(self.http.request.call_count, 4)

    def test_partial_read_retains_results_and_never_resubmits(self):
        saved = []
        self.respond(
            info(),
            rows(),
            retrieve(answer_markdown="First", web_searched=True),
            TimeoutError(),
        )
        with self.assertRaisesRegex(ProviderPaused, "timeout"):
            self.collect(on_answer=saved.append)
        self.assertEqual([a["id"] for a in saved], ["a1"])
        self.assertEqual(
            [x.args[0] for x in self.http.request.call_args_list], ["GET"] * 4
        )
        self.respond(
            info(), rows(), retrieve(answer_markdown="Second", web_searched=True)
        )
        recovered = self.collect(
            saved_answers=({**saved[0], "origin": "olostep"},), on_answer=saved.append
        )
        self.assertEqual(recovered, saved)
        self.assertEqual([a["text"] for a in saved], ["First", "Second"])
        self.assertEqual(
            [call.args for call in self.http.request.call_args_list[4:]],
            [
                ("GET", "/v1/batches/batch_1"),
                ("GET", "/v1/batches/batch_1/items?status=completed"),
                ("GET", "/v1/retrieve?retrieve_id=ret_1&formats=json"),
            ],
        )

    def test_collection_revalidates_saved_items_before_new_retrieval_or_writes(self):
        stored = {
            **items()[1][0],
            "origin": "olostep",
            "text": "Saved",
            "status": "ok",
            "sources": [],
        }
        callback = Mock()
        for invalid in (
            (stored, stored),
            ({**stored, "id": "missing"},),
            ({**stored, "question_id": "wrong"},),
            ({**stored, "provider": AIO},),
            ({**stored, "repeat": 2},),
            ({**stored, "origin": "manual"},),
            ({**stored, "text": ""},),
            ({**stored, "status": "error", "error_code": "item_failed"},),
        ):
            self.respond(info(), rows())
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.collect(saved_answers=invalid, on_answer=callback)
        swapped = rows()
        swapped["items"][0]["url"] = BASE[GPT] + quote(PROMPTS[0], safe="")
        for messages in (
            (info(), swapped),
            (info(), rows(indices=[0]), rows(indices=[1], status="failed")),
            (info(status="failed"),),
            (info(), {**rows(), "id": "different_batch"}),
        ):
            self.respond(*messages)
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.collect(saved_answers=(stored,), on_answer=callback)
        callback.assert_not_called()
        self.assertTrue(
            all("/retrieve?" not in c.args[1] for c in self.http.request.call_args_list)
        )

    def test_completed_failures_and_empty_overviews_are_immutable_too(self):
        self.respond(
            info(AIO),
            rows(AIO, [0]),
            rows(AIO, [1], "failed"),
            retrieve(
                answer_markdown="",
                sources=[],
                text_blocks=[],
                organic_results=[{"link": "https://organic.example/"}],
            ),
        )
        original = self.collect(AIO)
        self.assertEqual([a["status"] for a in original], ["no_overview", "error"])
        saved = tuple({**a, "origin": "olostep"} for a in reversed(original))
        callback = Mock()
        self.respond(info(AIO), rows(AIO, [0]), rows(AIO, [1], "failed"))
        self.assertEqual(
            self.collect(AIO, saved_answers=saved, on_answer=callback), original
        )
        callback.assert_not_called()
        self.assertEqual(self.http.request.call_count, 7)

    def test_rejects_wrong_parser_duplicate_sources_and_prompt_swaps(self):
        duplicate = rows()
        duplicate["items"][0]["retrieve_id"] = "ret_0"
        wrong_url = rows()
        wrong_url["items"][0]["url"] = "https://chatgpt.com/?q=wrong"
        for sequence in (
            [info(AIO)],
            [info(), duplicate],
            [info(), wrong_url],
            [info(), rows(), retrieve(answer_markdown="X", prompt=PROMPTS[1])],
        ):
            self.respond(*sequence)
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.collect()

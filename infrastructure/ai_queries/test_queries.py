import unittest
from unittest.mock import Mock

from infrastructure.ai_queries import (
    PROVIDERS,
    ProviderPaused,
    build_attempts,
    normalize_answer,
    run_attempt,
)


class AttemptsTest(unittest.TestCase):
    def setUp(self):
        self.questions = [
            {
                "id": f"q{n}",
                "job_id": "j1",
                "type": "buyer",
                "text": f"Where to go {n}?",
            }
            for n in range(1, 7)
        ]
        self.attempts = build_attempts(self.questions, PROVIDERS, 2)

    def test_complete_ordered_matrix_is_stable(self):
        self.assertEqual(len(self.attempts), 36)
        self.assertEqual(
            self.attempts, build_attempts(self.questions, list(PROVIDERS), 2)
        )
        self.assertEqual(
            self.attempts[5],
            {
                "id": "a6",
                "question_id": "q1",
                "provider": "google_ai_overviews",
                "repeat": 2,
            },
        )
        self.assertEqual(
            self.attempts[6],
            {
                "id": "a7",
                "question_id": "q2",
                "provider": "chatgpt_search",
                "repeat": 1,
            },
        )
        self.assertEqual(
            len(
                {(a["question_id"], a["provider"], a["repeat"]) for a in self.attempts}
            ),
            36,
        )

    def test_invalid_or_duplicate_jobs_fail_before_sending(self):
        q = self.questions[0]
        for questions in (
            [],
            [q, q],
            [{**q, "text": " "}],
            [{**q, "id": "a/.."}],
            [{**q, "text": "a" * 2001}],
            [None],
        ):
            with self.subTest(questions=questions), self.assertRaises(ValueError):
                build_attempts(questions, PROVIDERS, 1)
        for providers in ([], ["grok", "grok"], ["other"], "grok", [None]):
            with self.subTest(providers=providers), self.assertRaises(ValueError):
                build_attempts([q], providers, 1)
        for repeats in (0, -1, 1.5, True, 6):
            with self.subTest(repeats=repeats), self.assertRaises(ValueError):
                build_attempts([q], PROVIDERS, repeats)
        with self.assertRaisesRegex(ValueError, "too_many_attempts"):
            build_attempts(
                [{"id": f"q{i}", "text": str(i)} for i in range(9)], PROVIDERS, 5
            )

    def test_only_the_question_is_dispatched_and_evidence_is_preserved(self):
        source = {"url": "https://shop.example/#start", "title": "Offer"}
        text = "  **Kursraum** \n[link](https://shop.example/#start)\n"
        adapter = Mock(
            return_value={
                "status": "ok",
                "text": text,
                "sources": [{**source, "tracking": "x"}],
                "debug": "internal",
            }
        )
        attempt = self.attempts[0]
        answer = run_attempt(
            {**attempt, "offer": "private"}, self.questions[0]["text"], adapter
        )
        adapter.assert_called_once_with("Where to go 1?")
        self.assertEqual(
            answer, {**attempt, "status": "ok", "text": text, "sources": [source]}
        )

    def test_statuses_are_mutually_exclusive(self):
        aio, gpt = self.attempts[5], self.attempts[0]
        self.assertEqual(
            normalize_answer(aio, {"status": "no_overview"}),
            {**aio, "status": "no_overview", "text": None, "sources": []},
        )
        self.assertEqual(
            normalize_answer(gpt, {"status": "error", "error_code": "timeout"}),
            {
                **gpt,
                "status": "error",
                "error_code": "timeout",
                "text": None,
                "sources": [],
            },
        )
        for result in (
            {"status": "ok", "text": " "},
            {"status": "error"},
            {"status": "ok", "text": "X", "error_code": "other"},
            {"status": "error", "error_code": "personal details!"},
            {"status": "ok", "text": "\ud800"},
            {"status": "no_overview"},
            {"status": "unknown"},
        ):
            with self.subTest(result=result), self.assertRaises(ValueError):
                normalize_answer(gpt, result)
        with self.assertRaises(ValueError):
            normalize_answer(aio, {"status": "no_overview", "text": "Search results"})

    def test_attempt_cannot_be_relabelled(self):
        attempt = self.attempts[0]
        for field, value in (
            ("id", "a2"),
            ("question_id", "q3"),
            ("repeat", True),
            ("provider", "grok"),
            ("repeat", 1.0),
        ):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "attempt_mismatch"),
            ):
                normalize_answer(
                    attempt, {field: value, "status": "ok", "text": "example"}
                )

    def test_unsafe_or_oversized_citations_rejected_without_fetching(self):
        for sources in (
            [{"url": "javascript:alert(1)"}],
            [{"url": "https://127.0.0.1"}],
            [{"url": "https://user:pass@shop.example"}],
            [{"url": "https://shop.example", "title": "x" * 513}],
            [{"url": "https://shop.example"}] * 65,
            [None],
            "https://shop.example",
        ):
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                normalize_answer(
                    self.attempts[0], {"status": "ok", "text": "X", "sources": sources}
                )

    def test_explicit_citation_flag_must_be_boolean_true(self):
        source = {"url": "https://shop.example/", "title": "Offer"}
        answer = {"status": "ok", "text": "X", "sources": [{**source, "cited": True}]}
        self.assertEqual(
            normalize_answer(self.attempts[0], answer)["sources"], [source]
        )
        for flag in (False, None, 1, "true", [], {}):
            answer["sources"][0]["cited"] = flag
            with (
                self.subTest(flag=flag),
                self.assertRaisesRegex(ValueError, "uncited_source"),
            ):
                normalize_answer(self.attempts[0], answer)

    def test_uncertain_dispatch_never_retried(self):
        for exc, code in (
            (TimeoutError(), "timeout"),
            (OSError("private"), "network_error"),
            (ProviderPaused("quota_exceeded"), "quota_exceeded"),
        ):
            adapter = Mock(side_effect=exc)
            with self.subTest(code=code), self.assertRaises(ProviderPaused) as ctx:
                run_attempt(self.attempts[0], "What?", adapter)
            adapter.assert_called_once_with("What?")
            self.assertEqual(ctx.exception.code, code)

    def test_malformed_adapter_result_is_an_error_not_an_observation(self):
        self.assertEqual(
            run_attempt(self.attempts[0], "What?", lambda _: None)["error_code"],
            "invalid_answer",
        )
        adapter = Mock()
        with self.assertRaises(ValueError):
            run_attempt(self.attempts[0], "", adapter)
        adapter.assert_not_called()

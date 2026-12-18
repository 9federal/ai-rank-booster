"""Receipt-only partial reads with synthetic Google batch responses."""

import unittest
from unittest.mock import patch

from infrastructure.ai_queries import ProviderPaused
from infrastructure.integrations import olostep

from .test_olostep import AIO, info, items, retrieve, rows


class PartialCollectionTest(unittest.TestCase):
    def setUp(self):
        self.request = self.enterContext(patch.object(olostep, "_request"))
        self.pending = info(AIO, "in_progress")
        self.saved = []

    def read(self, *responses, **options):
        self.request.side_effect = responses
        return olostep.collect(
            "simulation",
            AIO,
            "batch_1",
            items(AIO),
            saved_answers=tuple(self.saved),
            on_answer=lambda a: self.saved.append({**a, "origin": "olostep"}),
            **options,
        )

    def test_partial_reads_are_opt_in_and_never_terminate_or_refetch_saved_items(self):
        self.assertIsNone(self.read(self.pending))
        self.assertEqual(self.request.call_count, 1)
        self.assertIsNone(
            self.read(
                self.pending,
                rows(AIO, [1]),
                retrieve(answer_markdown="Second"),
                allow_partial=True,
            )
        )
        self.assertEqual([a["id"] for a in self.saved], ["a2"])
        self.assertIsNone(self.read(self.pending, rows(AIO, []), allow_partial=True))
        self.assertIsNone(
            self.read(
                self.pending,
                {**rows(AIO, [1]), "cursor": 2},
                rows(AIO, [0]),
                retrieve(answer_markdown="First"),
                allow_partial=True,
            )
        )
        self.assertEqual([a["id"] for a in self.saved], ["a2", "a1"])
        result = self.read(info(AIO), rows(AIO), allow_partial=True)
        self.assertEqual([a["text"] for a in result], ["First", "Second"])
        self.assertEqual(len(self.saved), 2)
        paths = []
        for request in self.request.call_args_list:
            self.assertEqual(len(request.args), 2)  # No POST payload.
            paths.append(request.args[1])
        self.assertFalse(any("status=failed" in path for path in paths))
        self.assertEqual(sum("/retrieve?" in path for path in paths), 2)

    def test_incomplete_or_failed_parser_output_never_becomes_a_pending_failure(self):
        self.assertIsNone(
            self.read(
                self.pending,
                rows(AIO),
                retrieve(error="failed"),
                retrieve(),
                allow_partial=True,
            )
        )
        self.assertEqual(self.saved, [])

    def test_wait_for_publication_before_consuming_a_pending_list(self):
        self.assertIsNone(
            self.read({**self.pending, "completed_urls": 0}, allow_partial=True)
        )
        self.assertEqual(self.request.call_count, 1)
        for unpublished in (
            {},
            {"items": []},
            {**rows(AIO), "status": "in_progress"},
            {"id": "batch_1", "status": "completed", "items": None},
        ):
            self.assertIsNone(self.read(self.pending, unpublished, allow_partial=True))
            self.assertEqual(self.saved, [])
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.read(info(AIO), unpublished, allow_partial=True)

    def test_bad_optional_page_is_downgraded_only_when_receipt_is_pending(self):
        incomplete = rows(AIO)
        incomplete["items"][0].pop("retrieve_id")
        for unpublished in (
            incomplete,
            ProviderPaused("invalid_response"),
        ):
            with self.assertRaisesRegex(ProviderPaused, "partial_unavailable"):
                self.read(self.pending, unpublished, allow_partial=True)
            self.assertEqual(self.saved, [])
            with self.assertRaisesRegex(ProviderPaused, "invalid_response"):
                self.read(info(AIO), unpublished, allow_partial=True)
        for code in ("live_stopped", "rate_limited", "unauthorized"):
            with self.assertRaisesRegex(ProviderPaused, code):
                self.read(self.pending, ProviderPaused(code), allow_partial=True)

    def test_receipt_mismatch_never_degrades_to_a_pending_check(self):
        for change in (
            {"id": "foreign"},
            {"total_urls": 3},
            {"parser": "other"},
        ):
            with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
                self.read({**self.pending, **change}, allow_partial=True)
        self.assertEqual(self.saved, [])

    def test_malformed_pending_content_does_not_hide_its_sibling(self):
        self.assertIsNone(
            self.read(
                self.pending,
                rows(AIO),
                {"json_content": "{"},
                retrieve(answer_markdown="Ready"),
                allow_partial=True,
            )
        )
        self.assertEqual([a["id"] for a in self.saved], ["a2"])
        answers = self.read(info(AIO), rows(AIO), retrieve(answer_markdown="Later"))
        self.assertEqual([a["text"] for a in answers], ["Later", "Ready"])
        self.assertEqual(len(self.saved), 2)

    def test_foreign_answers_are_never_saved_and_fail_terminal_validation(self):
        swapped = retrieve(prompt="A different question", answer_markdown="Unrelated")
        with self.assertRaisesRegex(ProviderPaused, "partial_unavailable"):
            self.read(self.pending, rows(AIO), swapped, allow_partial=True)
        with self.assertRaisesRegex(ProviderPaused, "batch_mismatch"):
            self.read(info(AIO), rows(AIO), swapped, allow_partial=True)
        self.assertEqual(self.saved, [])

    def test_reject_mismatched_page_or_item_before_any_retrieval(self):
        for change in (
            {"custom_id": "foreign"},
            {"url": "https://wrong.example/"},
            {"retrieve_id": "ret_1"},
            {"retrieve_id": "../bad"},
            {"batch_id": "foreign"},
        ):
            page = rows(AIO)
            if "batch_id" in change:
                page.update(change)
            else:
                page["items"][1].update(change)
            with self.subTest(change=change), self.assertRaises(ProviderPaused):
                self.read(self.pending, page, allow_partial=True)
        self.assertEqual(self.saved, [])

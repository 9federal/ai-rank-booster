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

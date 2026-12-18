"""Cloud step 8 uses the team's evidence checks on one private model response."""

import unittest
from copy import deepcopy
from unittest.mock import Mock

import business_logic

from . import sample
from .team import Team, ranked_competitors


def mention(name, aid="a1", index=None, label=None):
    return {
        "name": name,
        "label": name if label is None else label,
        "answer_id": aid,
        "source_index": index,
    }


def answer(aid, text, *urls):
    return {
        "id": aid,
        "text": text,
        "status": "ok",
        "sources": [{"url": url} for url in urls],
    }


class CloudCompetitorTest(unittest.TestCase):
    def setUp(self):
        self.offer = sample.plan(None, None)["offer"] | {"aliases": ["TeamHub"]}
        self.callback = Team(business_logic).competitors
        self.answers = [
            answer(
                "a1",
                "Abendwerk, Bright Labs and Innova. TeamHub and Kursraum.",
                sample.RIVAL,
                "https://brightlabs.example/",
                "https://other.example/",
            ),
            answer(
                "a2",
                "Abendwerk and Bright Labs Academy. More at https://Innova.example/",
                "https://booking.example/abendwerk",
                "https://www.brightlabs.example/events",
            ),
        ]

    def repaired(self, items):
        original = {"items": deepcopy(items)}
        generate = Mock(return_value={"items": items})
        result, private = ranked_competitors(
            self.callback, self.offer, self.answers, generate
        )
        self.assertEqual(private, original)
        self.assertEqual(generate.return_value, original)
        generate.assert_called_once()
        return {r["name"]: r for r in result}

    def test_conflicting_urls_keep_exact_mentions_but_no_fetch_target(self):
        items = [
            mention("Abendwerk", index=0),
            mention("Abendwerk", "a2", 0),
            mention("Bright Labs", "a2", 1, "Bright Labs Academy"),
            mention("Bright Labs", index=1),
        ]
        with self.assertRaisesRegex(ValueError, "conflicting_sources"):
            business_logic.competitors(
                self.offer, self.answers, lambda *_: {"items": items}
            )
        rivals = self.repaired(items)
        self.assertEqual(set(rivals), {"Abendwerk", "Bright Labs"})
        for rival in rivals.values():
            self.assertEqual(rival["answer_ids"], ["a1", "a2"])
            self.assertIsNone(rival["url"])

    def test_keep_only_visible_labels_and_exclude_company_aliases(self):
        rivals = self.repaired(
            [
                mention("Bright Labs", index=1),
                mention("Bright Labs", "a2", label="Bright Labs Academy"),
                mention("TeamHub"),
                mention("Kursraum"),
                mention("Bright Labs", label="TeamHub"),
                mention("Innova", "a2"),
                mention("Unknown", label="Abendwerk"),
                mention("Abendwerk", "unknown"),
                mention("Invented"),
                None,
                {"answer_id": "a1"},
            ]
        )
        self.assertEqual(list(rivals), ["Bright Labs"])
        self.assertEqual(rivals["Bright Labs"]["answer_ids"], ["a1", "a2"])
        self.assertEqual(rivals["Bright Labs"]["url"], "https://brightlabs.example/")

    def test_exact_brand_inside_longer_labels_survives_without_granting_a_url(self):
        self.answers = [
            answer("a1", "My top pick is Meridian Atrium."),
            answer("a2", "Meridian Hall is also available."),
            answer(
                "a3", "See www.Meridian.example and https://other.example/Meridian."
            ),
        ]
        result = self.repaired(
            [
                mention("Meridian", label="Meridian Atrium"),
                mention("Meridian", "a2", label="Meridian Hall"),
                mention("Meridian", "a3"),
            ]
        )
        self.assertEqual(result["Meridian"]["answer_ids"], ["a1", "a2"])
        self.assertIsNone(result["Meridian"]["url"])

    def test_bad_index_or_unrelated_host_never_becomes_a_fetch_target(self):
        for index in (-1, 10, True, "1", 2):
            with self.subTest(index=index):
                result = self.repaired([mention("Bright Labs", index=index)])
                self.assertIsNone(result["Bright Labs"]["url"])
        for url in (
            sample.URL,
            "https://team.kursraum.example/",
            "http://brightlabs.example/",
        ):
            with self.subTest(url=url):
                self.answers[0]["sources"] = [{"url": url}]
                self.assertIsNone(
                    self.repaired([mention("Bright Labs", index=0)])["Bright Labs"][
                        "url"
                    ]
                )

    def test_shared_host_or_ambiguous_label_does_not_assign_ownership(self):
        self.answers[1]["text"] += " Studio."
        result = self.repaired(
            [
                mention("Abendwerk", index=0),
                mention("Bright Labs", index=0),
                mention("Abendwerk", "a2", label="Studio"),
                mention("Bright Labs", "a2", label="Studio"),
            ]
        )
        self.assertEqual(len(result), 2)
        for rival in result.values():
            self.assertIsNone(rival["url"])
            self.assertEqual(rival["answer_ids"], ["a1"])

    def test_empty_result_is_distinct_from_corrupt_or_unverifiable_guesses(self):
        self.assertEqual(self.repaired([]), {})
        for raw in (
            {"items": [mention("Unknown")]},
            {"items": [mention("Unknown", label="Innova")]},
            {"items": [mention("TeamHub")]},
            {"items": [None]},
            {"items": "invalid"},
            {"unexpected": []},
        ):
            with self.subTest(raw=raw):
                generate = Mock(return_value=raw)
                with self.assertRaises(ValueError):
                    self.callback(self.offer, self.answers, generate)
                generate.assert_called_once()

    def test_repair_precedes_the_cap_and_never_resubmits_to_the_model(self):
        names = [f"Venue {i:02}" for i in range(29)]
        self.answers = [answer("a1", ", ".join(names)), answer("a2", names[-1])]
        items = [mention(name) for name in names]
        items.extend([mention(names[-1], "a2"), mention("Unsupported")])
        rivals = self.repaired(items)
        self.assertEqual(list(rivals), [names[-1], *names[:23]])
        self.assertEqual(rivals[names[-1]]["answer_ids"], ["a1", "a2"])

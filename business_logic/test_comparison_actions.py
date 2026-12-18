"""One fictional survey answer, from competitor extraction to a supported edit."""

import unittest
from unittest.mock import Mock

from business_logic import actions, comparison, competitors
from infrastructure.competitor_site_fetching import fetch_competitor_pages
from infrastructure.site_scraping._extract import extract


class ComparisonActionsTest(unittest.TestCase):
    def test_follow_price_link_and_cite_both_sources(self):
        offer = {
            "url": "https://kursraum.example/workshop",
            "brand": "Kursraum",
            "product": "AI workshop",
            "market": "Vienna",
            "audience": "Beginners",
            "features": ["Beginner course"],
        }
        plan = {
            "offer": offer,
            "jobs": [
                {
                    "id": "j1",
                    "criteria": ["€25 or less"],
                    "goal": "Try AI",
                    "situation": "On a budget",
                }
            ],
            "questions": [
                {
                    "id": "q1",
                    "job_id": "j1",
                    "type": "constraint",
                    "text": "Which AI course costs at most €25?",
                }
            ],
        }
        root = "https://abendwerk.example/course"
        prices = "https://abendwerk.example/prices"
        statement = "I recommend Abendwerk because it costs €25."
        fact = "AI workshop for beginners costs €25 per session."
        answers = [
            {
                "id": "a1",
                "question_id": "q1",
                "text": statement,
                "status": "ok",
                "sources": [{"url": root, "title": "Abendwerk"}],
            }
        ]
        metrics = [
            {
                "brand": "Kursraum",
                "mentioned": 0,
                "recommended": 0,
                "first": 0,
                "cited": 0,
            },
            {
                "brand": "Abendwerk",
                "mentioned": 1,
                "recommended": 1,
                "first": 0,
                "cited": 1,
            },
        ]
        html = {
            root: '<h1>AI workshop</h1><a href="/prices">Preise</a>',
            prices: f"<p>{fact}</p>",
        }

        def read(url):
            return {
                "url": url,
                "status": "ok",
                **extract(html[url].encode(), "text/html", "utf-8", url),
            }

        generate = Mock(
            side_effect=[
                {
                    "items": [
                        {
                            "name": "Abendwerk",
                            "answer_id": "a1",
                            "label": "Abendwerk",
                            "source_index": 0,
                        }
                    ]
                },
                {
                    "items": [
                        {
                            "field": "price",
                            "page_index": 1,
                            "value": "€25 per session",
                            "quote": fact,
                        }
                    ]
                },
                {
                    "items": [
                        {
                            "action": "Check and display the price per session next to the booking button.",
                            "evidence": [
                                {"answer_id": "a1", "quote": statement, "fact_index": 0}
                            ],
                        }
                    ]
                },
            ]
        )
        rivals = competitors(offer, answers, generate)
        pages = fetch_competitor_pages(rivals, read)
        rows = comparison(plan, rivals, pages, generate)
        self.assertEqual(rows[0]["evidence"][0]["url"], prices)
        [edit] = actions(plan, answers, rivals, rows, metrics, generate)
        self.assertEqual(edit["target_url"], offer["url"])
        self.assertEqual(edit["answer_ids"], ["a1"])
        for excerpt in (statement, fact, prices):
            self.assertIn(excerpt, edit["observation"])

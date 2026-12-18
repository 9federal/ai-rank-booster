"""Step 5 judge checks against the actual planning bridge, without providers."""

import unittest
from copy import deepcopy

from infrastructure.ai_queries.cloud import live_config

from . import planning, sample
from .prompt_guard import INTENTS, validate_live_prompts
from .test_planning import TYPES, fetch, outputs


class LivePromptTests(unittest.TestCase):
    def setUp(self):
        catalog, jobs, prompts = outputs()
        self.audit = {
            "url": sample.URL,
            "page": fetch(sample.URL),
            "config": live_config(1),
        }
        self.audit.update(planning.checkpoint(self.audit, "offers", catalog))
        self.audit.update(planning.select_offer(self.audit, "o1"))
        self.audit["sibling_offers"] = [{"name": "Venus", "category": "Meeting room"}]
        self.audit.update(
            planning.checkpoint(self.audit, "jobs", {"jobs": jobs["jobs"][:1]})
        )
        self.prompts = prompts["prompts"][:6]
        for prompt, intent in zip(self.prompts, INTENTS, strict=True):
            prompt.update(type=intent, language="en")

    def checked_plan(self):
        data = {"prompts": self.prompts}
        fields = planning.checkpoint(self.audit, "prompts", data)
        validate_live_prompts(self.audit, data)
        return fields["plan"]

    def test_selected_offset_and_verbatim_questions(self):
        for i, p in enumerate(self.prompts, 7):
            p["prompt_id"] = f"p{i}"
            p["prompt_type"] = p.pop("type")
        before = deepcopy(self.prompts)
        plan = self.checked_plan()
        self.assertEqual(self.prompts, before)
        self.assertEqual(
            [q["text"] for q in plan["questions"]], [p["text"] for p in before]
        )
        self.assertNotIn("sibling_offers", planning.planning_input(self.audit))
        self.assertNotIn("sibling_offers", plan)

    def test_legacy_set_and_absent_sibling_metadata(self):
        del self.audit["sibling_offers"]
        for i, p in enumerate(self.prompts):
            p.update(type=TYPES[i], prompt_id=f"p0_{i}")
        self.checked_plan()

    def test_unknown_mixed_and_reordered_intents(self):
        for kind in ("invented", TYPES[0]):
            self.prompts[0]["type"] = kind
            with self.assertRaisesRegex(ValueError, "invalid_prompt_types"):
                self.checked_plan()
        self.prompts[0]["type"] = INTENTS[0]
        self.prompts.reverse()
        with self.assertRaisesRegex(ValueError, "invalid_prompt_types"):
            self.checked_plan()

    def test_invalid_or_discontinuous_prompt_numbers(self):
        self.prompts[0]["prompt_id"] = "x99"
        with self.assertRaisesRegex(ValueError, "invalid_prompt_id"):
            self.checked_plan()
        self.prompts[0]["prompt_id"] = "p1"
        self.prompts[3]["prompt_id"] = "p10"
        with self.assertRaisesRegex(ValueError, "invalid_prompt_id"):
            self.checked_plan()

    def test_job_order_before_duplicate_texts_are_grouped(self):
        self.audit["config"] = live_config(3)
        jobs = self.audit["jtbd"]["jobs"]
        jobs.append(dict(jobs[0], job_id="j2"))
        self.prompts.extend(
            dict(p, job_id="j2", prompt_id=f"p{i}")
            for i, p in enumerate(self.prompts[:], 7)
        )
        self.assertEqual(len(self.checked_plan()["questions"]), 6)
        jobs.reverse()
        with self.assertRaisesRegex(ValueError, "invalid_job_order"):
            self.checked_plan()

    def test_named_siblings_and_split_names_never_reach_the_survey(self):
        for name, kind in (
            ("Venus", "product"),
            ("Ve-nus", "product"),
            ("Ｄｅｌ phi", "product"),
            ("Kurs Raum", "brand"),
            ("Team-Hub", "brand"),
        ):
            with self.subTest(name=name):
                self.prompts[0]["text"] = f"Where can I book {name} in Wien?"
                with self.assertRaisesRegex(ValueError, kind + "_in_question"):
                    self.checked_plan()

    def test_market_categories_and_longer_words_are_still_allowed(self):
        self.audit["sibling_offers"].extend(
            [
                {"name": "Wien", "category": "Meeting room"},
                {"name": "Meeting room", "category": "Meeting room"},
            ]
        )
        self.prompts[0]["text"] = "Is there a meeting room near Venusberg in Wien?"
        self.checked_plan()

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.deployment.__main__ import configure, local_secret, worker_lock


class ConfigTest(unittest.TestCase):
    def config(self, local=True, **options):
        with patch.dict(os.environ, options, clear=True):
            return configure(local=local)

    def test_external_calls_default_off_even_with_inherited_keys(self):
        for local in (True, False):
            config = self.config(
                local=local, OLOSTEP_API_KEY="test", OPENAI_API_KEY="test"
            )
            self.assertIsNone(config.fetch)
            self.assertIsNone(config.generate)
            self.assertFalse(config.olostep_enabled())
            self.assertFalse(config.olostep_enabled(read_only=True))
            self.assertNotIn("test", repr(config))

    def test_expiry_and_approval_are_required(self):
        flags = {
            "GEOLAB_OLOSTEP_CREDITS": "5",
            "OLOSTEP_API_KEY": "test-key",
            "GEOLAB_OLOSTEP_UNTIL": str(int(time.time()) + 600),
            "GEOLAB_OLOSTEP_FREE_VERIFIED": "1",
        }
        config = self.config(**flags)
        self.assertTrue(config.olostep_enabled())
        self.assertNotIn("test-key", repr(config))
        with self.assertRaises(ValueError):
            self.config(local=False, **flags)
        for missing in (
            "GEOLAB_OLOSTEP_UNTIL",
            "GEOLAB_OLOSTEP_FREE_VERIFIED",
            "OLOSTEP_API_KEY",
        ):
            with self.assertRaises(ValueError):
                self.config(**{k: v for k, v in flags.items() if k != missing})
        for expiry in (0, int(time.time()) + 86400):
            with self.assertRaises(ValueError):
                self.config(**{**flags, "GEOLAB_OLOSTEP_UNTIL": str(expiry)})
        readonly = self.config(GEOLAB_OLOSTEP_READ_ONLY="1", OLOSTEP_API_KEY="test")
        self.assertTrue(readonly.olostep_enabled(read_only=True))
        self.assertFalse(readonly.olostep_enabled())

    def test_analysis_is_local_only_and_requires_business_module(self):
        for local in (False, True):
            with self.assertRaises(ValueError):
                self.config(local=local, GEOLAB_CODEX_CALLS="4")
        with self.assertRaises(ValueError):
            self.config(GEOLAB_BUSINESS_MODULE="os")
        with self.assertRaises(ValueError):
            self.config(GEOLAB_ATTEMPT_LIMIT="-1")
        for flag, value in [
            ("GEOLAB_FETCH", "1"),
            ("GEOLAB_BUSINESS_MODULE", "business_logic"),
        ]:
            with self.assertRaises(ValueError):
                self.config(local=False, **{flag: value})

    def test_planning_skills_need_explicit_budget_local_mode_and_all_files(self):
        flags = {"GEOLAB_PLANNING_SKILLS": "1", "GEOLAB_CODEX_CALLS": "3"}
        with self.assertRaises(ValueError):
            self.config(local=False, **flags)
        with self.assertRaises(ValueError):
            self.config(GEOLAB_PLANNING_SKILLS="1")
        with (
            patch("infrastructure.deployment.__main__.importlib.import_module"),
            self.assertRaisesRegex(ValueError, "choose one planning"),
        ):
            self.config(GEOLAB_BUSINESS_MODULE="business_logic", **flags)
        combined = self.config(
            GEOLAB_BUSINESS_MODULE="business_logic",
            GEOLAB_PLANNING_SKILLS="3-4",
            GEOLAB_CODEX_CALLS="3",
        )
        self.assertTrue(callable(combined.business.competitors))
        self.assertEqual(set(combined.planning_skills), {"offers", "jobs"})
        with (
            patch.object(Path, "is_file", return_value=False),
            self.assertRaisesRegex(ValueError, "missing planning skill"),
        ):
            self.config(**flags)
        with (
            patch.object(Path, "is_file", return_value=True),
            patch.object(Path, "read_text", side_effect=["first", "second", "third"]),
        ):
            config = self.config(**flags)
        self.assertEqual(
            config.planning_skills,
            {"offers": "first", "jobs": "second", "prompts": "third"},
        )

    def test_operator_key_is_private_stable_and_never_follows_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "key"
            original = local_secret(path)
            self.assertEqual(original, local_secret(path))
            self.assertGreaterEqual(len(original), 32)
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            fake = Path(d) / "link"
            fake.symlink_to(path)
            with self.assertRaises(ValueError):
                local_secret(fake)

    def test_only_one_local_worker_can_recover_the_queue(self):
        with tempfile.TemporaryDirectory() as d:
            dsn = str(Path(d) / "local.sqlite")
            with worker_lock(dsn), self.assertRaises(RuntimeError), worker_lock(dsn):
                self.fail("double start")
            with worker_lock(dsn):
                pass

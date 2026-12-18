import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from infrastructure.integrations import codex


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        check = patch.object(
            codex.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 0, stdout=b"Logged in using ChatGPT\n"
            ),
        )
        self.addCleanup(check.stop)
        self.login = check.start()

    def test_login_with_startup_warning_still_requires_unambiguous_chatgpt(self):
        warning = b"WARNING: proceeding, even though we could not create PATH aliases\n"
        self.login.return_value.stdout = warning + b"Logged in using ChatGPT\n"
        codex._check_login("/cli", {}, "/")
        self.login.return_value.stdout += b"Logged in using an API key\n"
        with self.assertRaises(codex.AnalysisUnavailable):
            codex._check_login("/cli", {}, "/")

    def test_api_login_or_ambiguous_cli_status_prevents_generation(self):
        with (
            patch.object(codex.shutil, "which", return_value="/cli"),
            patch.object(codex.subprocess, "Popen") as process,
        ):
            for output in (b"Logged in using an API key", b"", b"Unknown"):
                self.login.return_value.stdout = output
                with self.assertRaisesRegex(codex.AnalysisUnavailable, "login_unknown"):
                    codex.generate("extract", {})
            self.login.side_effect = subprocess.TimeoutExpired("codex", 5)
            with self.assertRaisesRegex(codex.AnalysisUnavailable, "login_unknown"):
                codex.generate("extract", {})
            process.assert_not_called()

    def test_ambiguous_model_output_never_crosses_stage_boundary(self):
        with (
            patch.object(codex.shutil, "which", return_value="/cli"),
            patch.object(codex.subprocess, "Popen") as process,
        ):
            process.return_value.returncode = 0
            for payload in (
                '{"x":0,"x":1}',
                '{"x":NaN}',
                '{"x":1e999}',
                "[] trailing",
                "42",
            ):

                def write(*args, output=payload, **kwargs):
                    Path(process.call_args.kwargs["cwd"], "result.json").write_text(
                        output
                    )

                process.return_value.communicate.side_effect = write
                with self.assertRaisesRegex(
                    codex.AnalysisUnavailable, "invalid_analysis"
                ):
                    codex.generate("test", {})

    def test_read_only_no_inherited_provider_secrets(self):
        with (
            patch.dict(
                os.environ,
                {
                    "OLOSTEP_API_KEY": "secret",
                    "OPENAI_API_KEY": "secret",
                    "GEOLAB_OPERATOR_SECRET": "secret",
                    "DATABASE_URL": "secret",
                },
            ),
            patch.object(codex.shutil, "which", return_value="/cli"),
            patch.object(codex.subprocess, "Popen") as process,
        ):

            def write(input_bytes, **kwargs):
                args = process.call_args.args[0]
                self.assertIn(b"untrusted-text", input_bytes)
                self.assertNotIn("untrusted-text", " ".join(args))
                self.assertIn("read-only", args)
                self.assertIn("--ephemeral", args)
                self.assertIn("shell_tool", args)
                self.assertIn('web_search="disabled"', args)
                self.assertFalse(
                    any(v == "secret" for v in process.call_args.kwargs["env"].values())
                )
                Path(args[args.index("--output-last-message") + 1]).write_text(
                    '{"ok":true}'
                )

            process.return_value.communicate.side_effect = write
            process.return_value.returncode = 0
            self.assertEqual(
                codex.generate("extract", {"page": "untrusted-text"}), {"ok": True}
            )
            self.assertFalse(Path(process.call_args.kwargs["cwd"]).exists())

    def test_timeout_once_no_retry_and_no_fallback(self):
        with (
            patch.object(codex.shutil, "which", return_value="/cli"),
            patch.object(codex.subprocess, "Popen") as process,
            patch.object(codex.os, "killpg") as kill,
        ):
            process.return_value.communicate.side_effect = subprocess.TimeoutExpired(
                "codex", 1
            )
            with self.assertRaisesRegex(codex.AnalysisUnavailable, "analysis_timeout"):
                codex.generate("extract", {}, timeout=1)
            self.assertEqual(process.call_count, 1)
            kill.assert_called_once()

    def test_malformed_json_or_too_large_input(self):
        with (
            patch.object(codex.shutil, "which", return_value="/cli"),
            patch.object(codex.subprocess, "Popen") as process,
        ):
            with self.assertRaisesRegex(
                codex.AnalysisUnavailable, "analysis_input_limit"
            ):
                codex.generate("extract", "x" * 170000)
            process.assert_not_called()
            process.return_value.returncode = 0
            with self.assertRaises(codex.AnalysisUnavailable):
                codex.generate("extract", {"page": "raw text"})

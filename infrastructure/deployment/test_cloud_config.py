"""Cloud startup is fail-closed. Disabled accounts must still serve the demo."""

import time
import unittest
from unittest.mock import Mock, patch

from infrastructure.api.judge import create_judge_app
from infrastructure.api.test_workflow import local_store
from infrastructure.database.judge import Judges

from . import __main__, cloud, render
from .test_render import DSN, ORIGIN, SECRET

BASE = {
    "GEOLAB_MODE": "cloud",
    "RENDER_EXTERNAL_URL": ORIGIN,
    "GEOLAB_OPERATOR_SECRET": SECRET,
    "PORT": "10000",
    "DATABASE_URL": DSN,
}


def live():
    return BASE | {
        "OLOSTEP_API_KEY": "olostep_" + "a" * 32,
        "OPENROUTER_API_KEY": "sk-or-v1-" + "b" * 64,
        "GEOLAB_FREE_UNTIL": str(int(time.time()) + 600),
        "GEOLAB_OLOSTEP_FREE_VERIFIED": "1",
        "GEOLAB_OPENROUTER_FREE_VERIFIED": "1",
    }


class CloudConfigTest(unittest.TestCase):
    def test_only_cloud_accepts_this_environment(self):
        self.assertEqual(
            cloud.settings(BASE), (ORIGIN, SECRET, 10000, DSN + "?sslmode=require")
        )
        with self.assertRaises(ValueError):
            render.settings(live())
        for name, value in (
            ("GEOLAB_MODE", "local"),
            ("GEOLAB_PUBLIC", "1"),
            ("GEOLAB_CODEX_CALLS", "1"),
            ("GEOLAB_OPERATOR_SECRET", "short"),
            ("DATABASE_URL", "sqlite"),
            ("DATABASE_URL", DSN + "?sslmode=disable"),
            ("RENDER_EXTERNAL_URL", "https://other.invalid"),
            ("GEOLAB_BUSINESS_MODULE", "business_logic"),
            ("OPENAI_API_KEY", "unexpected"),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                cloud.settings(BASE | {name: value})

    def test_no_keys_missing_confirmation_or_expiry_leave_automatic_dispatch_disabled(
        self,
    ):
        flags = live()
        for key in flags.keys() - BASE.keys():
            service = cloud.configure(flags | {key: ""})
            self.assertFalse(service.olostep_enabled())
            self.assertIsNone(service.generate)
        for seconds in (-60, 86401):
            service = cloud.configure(
                flags | {"GEOLAB_FREE_UNTIL": str(int(time.time()) + seconds + 3)}
            )
            self.assertFalse(service.olostep_enabled())
        service = cloud.configure(flags)
        self.assertTrue(service.cloud)
        self.assertTrue(service.olostep_enabled())
        self.assertEqual(
            service.limits,
            {"olostep": 2400, "survey": 600, "pages": 1250, "analysis": 250},
        )
        self.assertNotIn(flags["OLOSTEP_API_KEY"], repr(service))
        self.assertNotIn(flags["OPENROUTER_API_KEY"], repr(service))
        service.halted.set()
        with self.assertRaisesRegex(
            cloud.cloud_ai.AnalysisUnavailable, "analysis_stopped"
        ):
            service.generate.check_allowance()

    def test_static_scope_demo_and_health_without_credentials(self):
        store = local_store(self)
        judges = Judges(store, cloud.configure(BASE))
        client = create_judge_app(judges, ORIGIN, SECRET).test_client()
        for path in (
            "/",
            "/demo",
            "/healthz",
            "/static/judge.css",
            "/static/judge.js",
            "/report-assets/report.css",
        ):
            with client.get(path, base_url=ORIGIN) as response:
                self.assertEqual(response.status_code, 200, path)
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assertIn(
                    "frame-ancestors 'none'",
                    response.headers["Content-Security-Policy"],
                )
        for path in (
            "/api/session",
            "/static/app.js",
            "/static/app.css",
            "/internal/completed",
        ):
            with client.get(path, base_url=ORIGIN) as response:
                self.assertEqual(response.status_code, 404, path)
        self.assertEqual(store.usage(), {})

    def test_lock_handover_and_receipt_collection_after_expiry(self):
        judges = Mock()
        judges.services = cloud.configure(live())
        judges.store.acquire_worker_lock.side_effect = [RuntimeError("busy"), None]
        judges.active.return_value = "selected"
        judges.store.get.return_value = {"status": "done"}
        end = Mock()
        end.is_set.side_effect = [False, False, True]
        with (
            patch.object(cloud, "CloudWorker") as worker,
            self.assertLogs(cloud.__name__, level="WARNING"),
            patch("time.time", return_value=time.time() + 1800),
        ):
            self.assertFalse(judges.services.olostep_enabled())
            cloud.supervise(judges, end)
            worker.return_value.run_once.assert_called_once_with("selected")

    def test_worker_failure_logging_never_includes_provider_text(self):
        judges, end = Mock(), Mock()
        judges.services = cloud.configure(live())
        judges.store.get.return_value = {
            "status": "paused",
            "stage": "8",
            "error_code": "private provider message",
        }
        end.is_set.side_effect = [False, True]
        with (
            patch.object(cloud, "CloudWorker"),
            self.assertLogs(cloud.__name__, level="WARNING") as logs,
        ):
            cloud.supervise(judges, end)
        self.assertIn("stage 8 (unavailable)", logs.output[0])
        self.assertNotIn("private", logs.output[0])

    def test_profile_selection(self):
        for name, module in (("reports", render), ("cloud", cloud)):
            with (
                patch.dict("os.environ", {"GEOLAB_MODE": name}, clear=True),
                patch.object(module, "main") as main,
                patch("os.umask"),
                patch("logging.basicConfig"),
                patch("logging.getLogger"),
            ):
                __main__.main()
                main.assert_called_once_with()

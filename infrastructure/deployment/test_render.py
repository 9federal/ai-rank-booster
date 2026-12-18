"""Exercise the Render entry point with a local database and simulated HTTP."""

import unittest
from unittest.mock import patch

from infrastructure.api.check_contract import example
from infrastructure.api.test_workflow import local_store
from infrastructure.deployment import render

ORIGIN = "https://geolab-reports.onrender.com"
DSN = "postgresql://sample:synthetic@dpg-example-a:5432/reports"
SECRET = "offline-example-secret-for-testing"
ENV = {
    "GEOLAB_PUBLIC": "1",
    "GEOLAB_OPERATOR_SECRET": SECRET,
    "DATABASE_URL": DSN,
    "RENDER_EXTERNAL_URL": ORIGIN,
    "PORT": "10000",
}


class RenderTest(unittest.TestCase):
    def test_runtime_requires_https_secret_and_private_postgres_tls(self):
        tls = DSN + "?sslmode=require"
        self.assertEqual(render.settings(ENV), (ORIGIN, SECRET, 10000, tls))
        self.assertEqual(render.private_dsn(tls), tls)
        for key in ENV:
            with self.subTest(key=key), self.assertRaises(ValueError):
                render.settings({**ENV, key: ""})
        for change in (
            {"RENDER_EXTERNAL_URL": ORIGIN.replace("https", "http")},
            {"RENDER_EXTERNAL_URL": ORIGIN + ".example"},
            {"GEOLAB_PUBLIC": "0"},
            {"GEOLAB_OPERATOR_SECRET": "short"},
            {"XAI_API_KEY": "test"},
            {"OLOSTEP_API_KEY": "test"},
            {"GEOLAB_FETCH": "1"},
            {"GEOLAB_GROK_CALLS": "5"},
            {"GEOLAB_PLANNING_SKILLS": "3-4"},
            {"GEOLAB_BUSINESS_MODULE": "business_logic"},
            {"PORT": "100000"},
        ):
            with self.assertRaises(ValueError):
                render.settings({**ENV, **change})

    def test_public_database_and_unsafe_overrides_fail_closed(self):
        for dsn in (
            "runs/local.sqlite",
            DSN.replace("dpg-example-a", "dpg-example-a.render.com"),
            DSN.replace("dpg-example-a", "localhost"),
            DSN + "?sslmode=disable",
            DSN + "?hostaddr=127.0.0.1",
            DSN + "?service=other",
            "malformed synthetic",
        ):
            with self.assertRaises(ValueError) as caught:
                render.private_dsn(dsn)
            self.assertNotIn("synthetic", str(caught.exception))

    def test_startup_binds_platform_port_and_closes_without_a_queue(self):
        with (
            patch.dict(render.os.environ, ENV, clear=True),
            patch.object(render, "Store") as store,
            patch.object(render, "create_server") as create_server,
            patch.object(render.signal, "signal") as signal,
            patch.object(render.Worker, "start", side_effect=AssertionError),
        ):
            server = create_server.return_value
            server.run.side_effect = lambda: signal.call_args.args[1]()
            with self.assertRaises(SystemExit) as stopped:
                render.main()
            self.assertEqual(stopped.exception.code, 0)
            store.assert_called_once_with(DSN + "?sslmode=require")
            store.return_value.close.assert_called_once()
            self.assertEqual(create_server.call_args.kwargs["host"], "0.0.0.0")
            self.assertEqual(create_server.call_args.kwargs["port"], 10000)
            self.assertFalse(create_server.call_args.kwargs["expose_tracebacks"])
            server.close.assert_called_once()

    def test_isolated_public_import_publish_and_revoke(self):
        audit = example()
        db = local_store(self)
        with patch.object(render.Worker, "start", side_effect=AssertionError):
            app = render.report_app(db, ORIGIN, SECRET)
        client = app.test_client()
        reader = app.test_client()
        self.assertEqual(reader.get("/healthz", base_url=ORIGIN).status_code, 200)
        self.assertEqual(reader.get("/demo", base_url=ORIGIN).status_code, 404)
        self.assertEqual(reader.get("/api/audits", base_url=ORIGIN).status_code, 401)
        self.assertEqual(
            reader.get("/healthz", base_url="https://other.example").status_code, 400
        )
        headers = {"Origin": ORIGIN}

        def post(path, body):
            return client.post(path, base_url=ORIGIN, headers=headers, json=body)

        session = post("/api/login", {"secret": SECRET})
        self.assertEqual(session.status_code, 200)
        for flag in ("Secure", "HttpOnly", "SameSite=Strict"):
            self.assertIn(flag, session.headers["Set-Cookie"])
        for field in ("local", "grok_enabled", "olostep_enabled", "fetch_enabled"):
            self.assertFalse(session.json[field])
        self.assertFalse(any(session.json["limits"].values()))
        self.assertEqual(post("/api/import", {"audit": audit}).status_code, 403)
        headers.update(
            {"X-CSRF-Token": session.json["csrf"], "Idempotency-Key": "example"}
        )
        self.assertEqual(post("/api/start", {"url": audit["url"]}).status_code, 403)
        imported = post("/api/import", {"audit": audit})
        self.assertEqual(imported.status_code, 200)
        path = "/api/audits/" + imported.json["audit_id"]
        self.assertEqual(post(path + "/grok/a1", {}).status_code, 403)
        share = post(path + "/publish", {"answer_ids": ["a1"]})
        self.assertEqual(share.status_code, 201)
        url = share.json["url"]
        report = reader.get(url, base_url=ORIGIN)
        self.assertEqual(report.status_code, 200)
        self.assertNotIn(SECRET, report.get_data(as_text=True))
        self.assertEqual(post(path + "/unpublish", {}).status_code, 200)
        self.assertEqual(reader.get(url, base_url=ORIGIN).status_code, 404)
        self.assertEqual(db.usage(), {})

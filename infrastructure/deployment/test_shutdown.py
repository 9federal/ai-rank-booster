"""Exercise the real local service lifecycle with a delayed, offline batch receipt."""

import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from infrastructure.api import sample
from infrastructure.api.runner import DEFAULT_CONFIG, Services, Worker
from infrastructure.database import Store
from infrastructure.deployment.__main__ import main
from infrastructure.integrations import olostep


def _serve():
    def submit(*args, before_request):
        before_request()
        with Path("requests").open("a") as log:
            log.write("POST\n")
        # A previous three-second worker join lost this receipt on SIGTERM.
        time.sleep(4)
        return "offline-receipt"

    with (
        patch.object(olostep, "submit", submit),
        patch.object(
            socket.socket, "connect", side_effect=AssertionError("outbound request")
        ),
    ):
        main()


@unittest.skipUnless(
    os.name == "posix", "Local deployment uses POSIX signals and file locks"
)
class ShutdownTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.dsn = str(self.root / "audit.sqlite")
        self.log = self.root / "requests"
        self.log.touch()
        with closing(Store(self.dsn)) as db:
            self.uid = db.create("offline", sample.URL, DEFAULT_CONFIG, "manual")[
                "audit_id"
            ]
            worker = Worker(db, Services(fetch=sample.fetch))
            worker.run_once()
            self.assertTrue(
                db.requeue(
                    self.uid, expected="awaiting_plan", plan=sample.plan(None, None)
                )
            )
            worker.run_once()
            self.assertEqual(db.get(self.uid)["error_code"], "awaiting_answers")
        self.path = "/api/audits/" + self.uid

    def request(self, path, body=None, status=200):
        with closing(HTTPConnection("127.0.0.1", self.port, timeout=5)) as conn:
            payload = None if body is None else json.dumps(body)
            conn.request("GET" if body is None else "POST", path, payload, self.headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            return json.loads(response.read())

    @contextmanager
    def server(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        origin = f"http://127.0.0.1:{self.port}"
        self.headers = {"Origin": origin, "Content-Type": "application/json"}
        env = {
            "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
            "PORT": str(self.port),
            "GEOLAB_DSN": self.dsn,
            "GEOLAB_OPERATOR_SECRET": "offline-shutdown-test-operator",
            "GEOLAB_OLOSTEP_FREE_VERIFIED": "1",
            "GEOLAB_OLOSTEP_CREDITS": "20",
            "GEOLAB_OLOSTEP_UNTIL": str(int(time.time()) + 600),
            "OLOSTEP_API_KEY": "offline",
        }
        code = "from infrastructure.deployment.test_shutdown import _serve; _serve()"
        with subprocess.Popen(
            [sys.executable, "-B", "-c", code],
            env=env,
            cwd=self.root,
            stdout=subprocess.PIPE,
            text=True,
        ) as child:
            try:
                self.assertTrue(
                    select.select([child.stdout], [], [], 10)[0], "startup timeout"
                )
                self.assertIn(origin, child.stdout.readline())
                session = self.request(
                    "/api/login", {"secret": env["GEOLAB_OPERATOR_SECRET"]}
                )
                self.assertTrue(session["olostep_enabled"])
                self.headers.update(
                    {
                        "Authorization": "Bearer " + session["token"],
                        "X-CSRF-Token": session["csrf"],
                    }
                )
                yield
            finally:
                child.terminate()  # SIGTERM only to this test's server.
                try:
                    self.assertEqual(child.wait(timeout=12), 0)
                except subprocess.TimeoutExpired:
                    child.kill()
                    raise

    def test_sigterm_while_awaiting_receipt(self):
        submit = self.path + "/batches/chatgpt_search/1/submit"
        with self.server():
            self.request(submit, {"credits": 5}, 202)
            deadline = time.monotonic() + 5
            while not self.log.stat().st_size and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(self.log.read_text(), "POST\n")
        with closing(Store(self.dsn)) as db:
            self.assertEqual(
                db.get(self.uid)["batches"]["chatgpt_search:1"]["id"], "offline-receipt"
            )
        with self.server():
            row = self.request(self.path)
            self.assertEqual(
                row["batches"]["chatgpt_search:1"]["id"], "offline-receipt"
            )
            self.assertIsNone(row["batch_job"])
            self.request(submit, {"credits": 5}, 409)
            self.assertEqual(self.request("/api/session")["usage"]["olostep"], 5)
        self.assertEqual(self.log.read_text(), "POST\n")

    def test_cold_start_and_manual_resume_discard_queued_submit(self):
        job = {
            "operation": "submit",
            "provider": "chatgpt_search",
            "repeat": 1,
            "credits": 5,
        }
        with closing(Store(self.dsn)) as db:
            self.assertTrue(db.requeue(self.uid, batch_job=job))
            self.assertEqual(db.get(self.uid)["status"], "queued")
        with self.server():
            row = self.request(self.path)
            self.assertEqual(
                (row["status"], row["error_code"]), ("paused", "interrupted")
            )
            self.assertTrue(row["can_resume"])
            self.request(self.path + "/resume", {}, 202)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                row = self.request(self.path)
                if row["status"] == "paused":
                    break
                time.sleep(0.01)
            self.assertEqual(row["error_code"], "awaiting_answers")
            self.assertIsNone(row["batch_job"])
            self.assertNotIn("olostep", self.request("/api/session")["usage"])
        self.assertEqual(self.log.read_text(), "")

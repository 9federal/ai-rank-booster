"""Exercise the CLI against in-memory fixtures, independent of docs/examples."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from . import check_contract, contracts


def invoke(*args, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    with (
        patch("sys.stdin", io.StringIO(stdin)),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        code = check_contract.main(args)
    return code, out.getvalue(), err.getvalue()


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.audit = check_contract.example()

    def invalid(self, expected):
        code, out, err = invoke("--input", "-", stdin=json.dumps(self.audit))
        self.assertEqual((code, out), (1, ""))
        self.assertIn(expected, err)
        self.assertNotIn("Traceback", err)

    def test_schemas_come_from_the_runtime_contracts(self):
        code, out, err = invoke("--schema")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            json.loads(out),
            {
                "plan": contracts.Plan.model_json_schema(),
                "competitors": contracts.COMPETITORS.json_schema(),
                "report": contracts.Report.model_json_schema(),
            },
        )

    def test_fresh_example_and_stdin_round_trip_without_network_or_disk_store(self):
        with (
            patch("socket.getaddrinfo") as dns,
            patch("socket.socket.connect") as connect,
            patch("subprocess.Popen") as popen,
            patch.object(check_contract, "Store", wraps=check_contract.Store) as store,
        ):
            code, out, err = invoke("--example")
            self.assertEqual((code, err), (0, ""))
            example = json.loads(out)
            self.assertNotEqual(example["audit_id"], self.audit["audit_id"])
            self.assertEqual(example["schema_version"], 1)
            self.assertEqual(example["status"], "partial")
            self.assertEqual(len(example["attempts"]), len(example["answers"]))
            self.assertEqual(
                invoke("--input", "-", stdin=out), (0, "OK (GeoLab v1)\n", "")
            )
            store.assert_called_once_with(":memory:")
            dns.assert_not_called()
            connect.assert_not_called()
            popen.assert_not_called()

    def test_compact_file_format_has_no_root_url_or_schedule(self):
        del self.audit["url"], self.audit["attempts"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "audit.json"
            path.write_text(
                json.dumps(self.audit, ensure_ascii=False), encoding="utf-8"
            )
            self.assertEqual(invoke("--input", str(path)), (0, "OK (GeoLab v1)\n", ""))

    def test_arbitrary_unique_ids_and_order(self):
        for row in self.audit["answers"] + self.audit["attempts"]:
            row["id"] = "case-" + row["id"]
        for row in self.audit["competitors"] + self.audit["report"]["actions"]:
            row["answer_ids"] = ["case-" + key for key in row["answer_ids"]]
        self.audit["answers"].reverse()
        check_contract.validate_audit(self.audit)
        self.audit["attempts"][0]["id"] = "different"
        self.invalid("attempts - answer_id_mismatch")

    def test_config_and_attempt_matrix_are_checked_with_or_without_schedule(self):
        for section in ("answers", "attempts"):
            with self.subTest(section=section):
                original = deepcopy(self.audit[section])
                rows = self.audit[section]
                rows[1]["id"] = rows[0]["id"]
                self.invalid(f"{section}[1].id - duplicate_id")
                rows[1]["id"] = "unique"
                rows[1]["repeat"] = rows[0]["repeat"]
                self.invalid("duplicate_or_unplanned_attempt")
                rows.pop(1)
                self.invalid("missing_attempts")
                self.audit[section] = original
        del self.audit["attempts"]
        self.audit["config"]["repeats"] = 3
        self.invalid("answers - missing_attempts")
        self.audit["config"]["repeats"] = True
        self.invalid("config - invalid_repeats")

    def test_schema_version_status_and_page_links(self):
        self.audit["schema_version"] = True
        self.invalid("audit.schema_version")
        self.audit["schema_version"] = 1
        self.audit["status"] = "done"
        self.invalid("status - coverage_mismatch")
        self.audit["status"] = "partial"
        self.audit["pages"][0]["competitor_id"] = "other"
        self.invalid("competitor_page_mismatch")
        self.audit["pages"].clear()
        self.invalid("missing_competitor_pages")

    def test_complete_audit_and_failed_competitor_page(self):
        for answer in self.audit["answers"]:
            if answer["status"] != "ok":
                answer.update(status="ok", text="Other options.")
                answer.pop("error_code", None)
        self.audit["report"]["coverage"].update(
            ok=len(self.audit["answers"]), error=0, no_overview=0
        )
        self.audit["status"] = "done"
        check_contract.validate_audit(self.audit)
        self.audit["pages"][0].update(status="error", text=None, error_code="timeout")
        self.invalid("status - coverage_mismatch")
        self.audit["status"] = "partial"
        self.audit["report"]["comparison"][0].update(
            features=None, price=None, terms=None
        )
        check_contract.validate_audit(self.audit)

    def test_validation_delegates_to_shared_stage_contracts(self):
        self.audit["plan"]["questions"][0]["job_id"] = "unknown"
        self.invalid("plan - unknown_job")
        self.audit["plan"]["questions"][0]["job_id"] = self.audit["plan"]["jobs"][0][
            "id"
        ]
        self.audit["answers"][0]["sources"][0]["cited"] = False
        self.invalid("answers[0] - uncited_source")
        self.audit["answers"][0]["sources"][0]["cited"] = True
        self.audit["competitors"][0]["answer_ids"] = ["missing"]
        self.invalid("competitors - unknown_answer")
        self.audit["competitors"][0]["answer_ids"] = [self.audit["answers"][0]["id"]]
        self.audit["report"]["metrics"][0]["first"] = 9
        self.invalid("report - invalid_count")
        self.audit["report"]["coverage"]["ok"] -= 1
        self.invalid("report - coverage_mismatch")

    def test_diagnostics_do_not_echo_data_or_file_paths(self):
        self.audit["plan"]["offer"]["url"] = "https://shop.example:secret/path"
        for args, stdin in [
            (["--input", "-"], json.dumps(self.audit)),
            (["--input", "-"], '{"secret":}'),
            (["--input", "-"], '{"secret":1,"secret":2}'),
            (["--input", "-"], '{"secret":NaN}'),
            (["--input", "-"], '{"secret":"\\u0000"}'),
            (["--input", "-"], '{"secret":"\\ud800"}'),
            (["--input", "missing/secret/file.json"], ""),
        ]:
            with self.subTest(args=args):
                code, out, err = invoke(*args, stdin=stdin)
                self.assertEqual((code, out), (1, ""))
                self.assertNotIn("secret", err)
                self.assertEqual(len(err.splitlines()), 1)

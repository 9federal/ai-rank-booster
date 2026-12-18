"""Report invariants shared by the operator handoff and offline JSON checker."""

import unittest

from . import check_contract, contracts


class ReportBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.audit = check_contract.example()
        self.report = self.audit["report"]
        self.comparison = self.report["comparison"][0]
        self.rival = self.audit["competitors"][0]

    def validate(self):
        return contracts.handoff("report", self.report, self.audit)

    def assert_rejected(self, reason):
        with self.assertRaisesRegex(ValueError, reason):
            self.validate()
        with self.assertRaisesRegex(check_contract.InvalidAudit, "report - " + reason):
            check_contract.validate_audit(self.audit)

    def test_operator_receives_exact_offer_name_even_if_client_metric_is_last(self):
        self.audit["plan"]["offer"]["brand"] = "Straße"
        self.report["metrics"][0]["brand"] = "STRASSE"
        self.report["metrics"].reverse()
        result = self.validate()
        self.assertEqual(result["metrics"][1]["brand"], "Straße")
        self.assertEqual(result["metrics"][1]["recommended"], 2)
        self.assertEqual(self.report["metrics"][1]["brand"], "STRASSE")
        normalized = check_contract.validate_audit(self.audit)
        self.assertEqual(normalized["report"], result)

    def test_unknown_website_requires_null_citation_count_even_for_zero(self):
        self.rival["url"] = None
        self.audit["pages"].clear()
        self.comparison.update(features=[], price=None, terms=None)
        metric = self.report["metrics"][1]
        metric["brand"] = self.rival["name"].upper()
        for n in (0, 1):
            with self.subTest(cited=n):
                metric["cited"] = n
                self.assert_rejected("cited_without_site")
        metric["cited"] = None
        self.assertEqual(self.validate(), self.report)
        check_contract.validate_audit(self.audit)
        self.comparison["price"] = "30 €"
        self.assert_rejected("comparison_without_page")

    def test_failed_page_keeps_citations_but_has_no_comparison_facts(self):
        self.audit["pages"][0].update(status="error", text=None, error_code="timeout")
        self.comparison.update(features=None, price=None, terms=None)
        self.assertEqual(self.validate()["metrics"][1]["cited"], 2)
        check_contract.validate_audit(self.audit)
        for field, value in (
            ("features", ["19:00"]),
            ("price", "30 €"),
            ("terms", "Booking required"),
        ):
            with self.subTest(field=field):
                self.comparison[field] = value
                self.assert_rejected("comparison_without_page")
                self.comparison[field] = None

    def test_another_rivals_successful_page_does_not_authorize_facts(self):
        self.audit["competitors"].append(
            {"id": "other", "name": "Other", "url": None, "answer_ids": ["a1"]}
        )
        self.report["metrics"].append(
            {
                "brand": "Other",
                "mentioned": 1,
                "recommended": 0,
                "first": 0,
                "cited": None,
            }
        )
        self.report["comparison"].insert(
            0,
            {"competitor_id": "other", "features": [], "price": "30 €", "terms": None},
        )
        self.assert_rejected("comparison_without_page")
        self.report["comparison"][0]["price"] = None
        self.assertEqual(self.validate(), self.report)
        check_contract.validate_audit(self.audit)

    def test_comparison_requires_matching_url_and_nonblank_page_text(self):
        page = self.audit["pages"][0]
        for changes in ({"url": "https://other.example/"}, {"text": "  "}):
            with self.subTest(changes=changes):
                self.audit["pages"] = [{**page, **changes}]
                with self.assertRaisesRegex(ValueError, "comparison_without_page"):
                    self.validate()


class NormalizedImportTest(unittest.TestCase):
    def test_compact_audit_rebuilds_original_ids_and_drops_worker_state(self):
        audit = check_contract.example()
        url = audit.pop("url")
        schedule = audit.pop("attempts")
        audit.update(
            stage="6", batch_job={"operation": "submit"}, batches={}, shares=["private"]
        )
        audit["page"]["url"] = url + "#fragment"
        audit["plan"]["offer"]["url"] = url + "#another"
        for row in schedule + audit["answers"]:
            row["id"] = "case-" + row["id"]
        for row in audit["competitors"] + audit["report"]["actions"]:
            row["answer_ids"] = ["case-" + key for key in row["answer_ids"]]
        audit["answers"].reverse()
        audit["answers"][0].pop("origin")
        normalized = check_contract.validate_audit(audit)
        self.assertEqual(
            set(normalized),
            {
                "schema_version",
                "audit_id",
                "url",
                "config",
                "mode",
                "status",
                "page",
                "plan",
                "attempts",
                "answers",
                "competitors",
                "pages",
                "report",
            },
        )
        self.assertEqual(normalized["url"], url)
        self.assertEqual(normalized["page"]["url"], url)
        self.assertEqual(normalized["plan"]["offer"]["url"], url)
        self.assertEqual(normalized["attempts"], schedule)
        self.assertNotIn("origin", normalized["answers"][0])
        self.assertEqual(check_contract.validate_audit(normalized), normalized)

    def test_explicit_schedule_and_validated_provenance(self):
        audit = check_contract.example()
        audit["attempts"].reverse()
        audit["attempts"][0]["private"] = True
        origins = ["manual", "olostep", "fixture"]
        for answer, origin in zip(audit["answers"], origins):
            answer.update(origin=origin, private=True)
        result = check_contract.validate_audit(audit)
        self.assertEqual([a["origin"] for a in result["answers"][:3]], origins)
        self.assertFalse(
            any("private" in r for r in result["attempts"] + result["answers"])
        )
        audit["answers"][0]["origin"] = "unknown"
        with self.assertRaisesRegex(check_contract.InvalidAudit, "invalid_origin"):
            check_contract.validate_audit(audit)

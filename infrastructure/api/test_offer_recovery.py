"""Cloud storefront extraction keeps complete, verbatim evidence per product."""

import json
import unittest
from copy import deepcopy

from infrastructure.integrations import cloud_ai

from . import planning, test_judge
from .check_contract import validate_audit
from .test_planning import outputs


class StorefrontTest(unittest.TestCase):
    def test_numbered_source_lines_survive_joined_markup_and_blank_lines(self):
        source = "Rooms\n\nMeetingraum in 1010 Wien\nab25 €/ Stunde\nBook now"
        payload = {"url": self.audit["url"], "page_text": source}
        body = json.loads(
            cloud_ai._request_body("Find products", payload, "offline-sentinel")
        )
        user = json.loads(body["messages"][1]["content"])
        self.assertEqual(user["page_text"]["3"], "ab25 €/ Stunde")
        spec = body["response_format"]["json_schema"]["schema"]
        refs = spec["$defs"]["Product"]["properties"]["quotes"]["items"]
        self.assertEqual(refs, {"type": "integer", "minimum": 1, "maximum": 4})
        raw = deepcopy(self.catalog)
        raw["offers"] = [dict(raw["offers"][0], quotes=[2, 3, 2])]
        restored = cloud_ai._restore_quotes(payload, raw)
        self.audit["page"]["text"] = source
        data = planning.checkpoint(self.audit, "offers", restored)["extraction"]
        self.assertEqual(
            data["offers"][0]["quotes"], ["Meetingraum in 1010 Wien", "ab25 €/ Stunde"]
        )
        self.assertEqual(raw["offers"][0]["quotes"], [2, 3, 2])
        for bad in (0, -1, 5, True, 1.0, "2", None):
            with self.subTest(bad=bad), self.assertRaises(cloud_ai.AnalysisUnavailable):
                cloud_ai._restore_quotes(payload, {"offers": [{"quotes": [2, bad]}]})

    def setUp(self):
        self.catalog = outputs()[0]
        self.audit = {
            "url": self.catalog["url"],
            "cloud_fence": 1,
            "page": {
                "url": self.catalog["url"],
                "status": "ok",
                "text": "Kursraum in Wien\nDelphi\nTeam’s room in Wien.\nBook now\nVenus\nRoom in Wien.",
            },
        }
        first, second = self.catalog["offers"]
        first["quotes"] = ["Delphi Team's room in Wien."]
        second["quotes"] = ["Venus Room in Wien."]
        self.catalog["offers"].append(
            dict(second, offer_id="o3", name="Unverified", quotes=["No such room"])
        )

    def extract(self):
        return planning.checkpoint(self.audit, "offers", self.catalog)["extraction"]

    def test_layout_changes_resolve_to_exact_original_text(self):
        original = deepcopy(self.catalog)
        offers = self.extract()["offers"]
        self.assertEqual(self.catalog, original)
        self.assertEqual([o["offer_id"] for o in offers], ["o1", "o2"])
        self.assertEqual(offers[0]["quotes"], ["Delphi\nTeam’s room in Wien."])
        self.assertEqual(offers[1]["quotes"], ["Venus\nRoom in Wien."])

    def test_no_partial_quotes_or_ambiguous_substitution(self):
        self.catalog["offers"][0]["quotes"].append("Free booking")
        self.assertEqual([o["name"] for o in self.extract()["offers"]], ["Venus"])
        self.audit["page"]["text"] += "\nVenus\nRoom in Wien."
        with self.assertRaisesRegex(ValueError, "quote_mismatch"):
            self.extract()

    def test_manual_handoffs_still_require_literal_matches(self):
        del self.audit["cloud_fence"]
        with self.assertRaisesRegex(ValueError, "quote_mismatch"):
            self.extract()

    def test_global_validation_is_never_bypassed(self):
        self.catalog["offers"][2]["offer_id"] = "o2"
        with self.assertRaisesRegex(ValueError, "duplicate_id"):
            self.extract()
        self.catalog["url"] = "https://other.example/"
        with self.assertRaisesRegex(ValueError, "offer_url_mismatch"):
            self.extract()

    def test_model_schema_binds_url_and_requires_product_quotes(self):
        payload = {"url": self.audit["url"], "page_text": self.audit["page"]["text"]}
        body = json.loads(
            cloud_ai._request_body("Find products", payload, "offline-sentinel")
        )
        spec = body["response_format"]["json_schema"]
        self.assertTrue(spec["strict"])
        schema = spec["schema"]
        self.assertEqual(schema["properties"]["url"]["enum"], [self.audit["url"]])
        self.assertEqual(
            schema["$defs"]["Product"]["properties"]["quotes"]["minItems"], 1
        )
        self.assertNotIn(payload["page_text"], body["messages"][0]["content"])

    def test_recovered_catalog_reaches_the_signed_picker_and_report(self):
        case = test_judge.JudgeTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        fetch = case.services.fetch.side_effect
        case.services.fetch.side_effect = lambda url: (
            self.audit["page"] if url == self.audit["url"] else fetch(url)
        )
        case.services.generate.side_effect = lambda task, data: (
            self.catalog if "page_text" in data else case.analysis(task, data)
        )
        uid = case.admit()
        path = f"{test_judge.AUDITS}/{uid}"
        self.assertEqual(case.run_job(uid)["error_code"], "awaiting_offer")
        self.assertEqual(
            case.get(path).json["offers"],
            [{"id": "o1", "name": "Delphi"}, {"id": "o2", "name": "Venus"}],
        )
        case.submit.assert_not_called()
        response = case.client.post(
            path + "/offer",
            json={"offer_id": "o1"},
            headers={"Origin": test_judge.ORIGIN},
            base_url=test_judge.ORIGIN,
        )
        self.assertEqual(response.status_code, 202)
        row = case.run_job(uid)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["report"]["coverage"]["ok"], 12)
        self.assertEqual(case.services.generate.call_count, 5)
        self.assertEqual(case.submit.call_count, 2)
        validate_audit(row)

    def test_no_evidence_stops_before_survey(self):
        case = test_judge.JudgeTest()
        self.addCleanup(case.doCleanups)
        case.setUp()
        # The default sample page contains none of the proposed excerpts.
        case.services.generate.side_effect = lambda *_: self.catalog
        row = case.run_job(case.admit())
        self.assertEqual(row.get("planning_error"), "quote_mismatch")
        self.assertEqual(case.services.generate.call_count, 1)
        case.submit.assert_not_called()

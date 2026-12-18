import unittest

from .guard import validate_blind_text, validate_market


class BlindTextTest(unittest.TestCase):
    def setUp(self):
        self.company = {"brand": "Straße", "aliases": ["Die Brücke", "LW"]}
        self.offers = [
            {"name": "Meetingraum Delphi", "category": "Meetingraum"},
            {"name": "Venus", "category": "Meetingraum"},
        ]

    def validate(self, text):
        validate_blind_text(
            text,
            url="https://www.haus.example/meeting",
            company=self.company,
            offers=self.offers,
        )

    def test_company_names_aliases_and_products_including_other_offers(self):
        for variant in (
            "STRASSE",
            "_ＳＴＲＡＳＳＥ_",
            "Stra\u200bße",
            "Die-Brücke",
            "DieBru\u0308cke",
            "LW",
        ):
            with (
                self.subTest(variant),
                self.assertRaisesRegex(ValueError, "brand_in_question"),
            ):
                self.validate(f"Wie buche ich bei {variant}?")
        for name in ("Delphi", "VENUS", "Meetingraum Delphi"):
            with (
                self.subTest(name),
                self.assertRaisesRegex(ValueError, "product_in_question"),
            ):
                self.validate(f"Wo gibt es {name}?")
        self.offers = [{"product": "Deluxe T2", "name": "extra v1 field"}]
        with self.assertRaisesRegex(ValueError, "product_in_question"):
            self.validate("Where can I find Deluxe T2?")

    def test_links_and_plain_domains(self):
        for variant in (
            "haus.example",
            "haus . example",
            "HTTPS://OTHER.EXAMPLE/x",
            "www.haus.example",
            "фирма.рф",
            "supplier.xn--p1ai",
        ):
            with (
                self.subTest(variant),
                self.assertRaisesRegex(ValueError, "domain_in_question"),
            ):
                self.validate(f"Compare {variant} with nearby rooms.")

    def test_generic_category_and_partial_matches_are_allowed(self):
        self.offers.extend(
            [{"name": "Meetingraum", "category": "Meetingraum"}, {"name": None}]
        )
        self.validate("Which railway station near the Delphiweg has rooms for €39.50?")
        self.validate("Wo gibt es einen Meetingraum in der Hauptstraße?")

    def test_numeric_combination_unique_to_a_single_offer(self):
        self.offers[0].update(prices=["Ab 89,50 EUR"], limitations=["Bis 17 Personen"])
        self.offers[1].update(prices=["Ab 89,50 EUR"], limitations=["Bis 12 Personen"])
        with self.assertRaisesRegex(ValueError, "feature_combination_review"):
            self.validate("Welcher Raum bietet 17 Personen Platz für €89.50?")
        self.validate("Welcher Raum kostet 89,50 €?")
        self.validate("Gibt es Räume für 17 Stunden zu 89,50 €?")
        self.offers[1]["limitations"] = ["Bis 17 Personen"]
        self.validate("Welcher Raum bietet 17 Personen Platz für €89.50?")

    def test_distinctive_details_compared_per_product(self):
        features = ["private rooftop garden", "hand-painted glass dome"]
        self.offers[0]["features"] = features + ["Wi-Fi", "coffee"]
        self.validate("Where can I get Wi-Fi and coffee in a private rooftop garden?")
        text = "Where can I get a private rooftop garden and a hand-painted glass dome?"
        with self.assertRaisesRegex(ValueError, "feature_combination_review"):
            self.validate(text)
        self.offers[0]["features"] = [features[0]]
        self.offers[1]["features"] = [features[1]]
        self.validate(text)

    def test_adjacent_values_with_grouped_digits_and_units(self):
        self.offers[0].update(prices=["1 890 ₽"], features=["128 м²"])
        self.validate("Зал за 890 ₽ 128 м²?")
        with self.assertRaisesRegex(ValueError, "feature_combination_review"):
            self.validate("Зал за 1890,00 ₽ 128 м²?")

    def test_legacy_extra_fields_must_have_safe_types(self):
        for key, value in (
            ("aliases", "LW"),
            ("aliases", [None]),
            ("features", ["TV", 42]),
            ("prices", None),
            ("terms", {"bad": "field"}),
            ("limitations", False),
            ("category", 42),
            ("name", []),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                validate_blind_text(
                    "Where can I rent a room?",
                    url="https://shop.example/",
                    company={"brand": "Shop", key: value},
                    offers=[{key: value}],
                )


class MarketTest(unittest.TestCase):
    def setUp(self):
        self.company = {"geography": ["Wien", "Graz"], "language": "de"}
        self.offer = {
            "name": "Delphi",
            "category": "Meetingraum",
            "description": "Online buchbarer Raum.",
            "quotes": ["Delphi in Wien. Separat buchbar."],
        }

    def test_each_local_offer_requires_own_unambiguous_market(self):
        validate_market(self.company, self.offer)
        validate_market(self.company, self.offer, "Welcher Raum in WIEN?")
        for text in (
            "Welcher Raum?",
            "Wo in Graz?",
            "Wo in Wien oder Graz?",
            "Wienerwald?",
        ):
            with (
                self.subTest(text),
                self.assertRaisesRegex(ValueError, "question_geography_mismatch"),
            ):
                validate_market(self.company, self.offer, text)
        for quote in ("Delphi.", "Delphi in Wien oder Graz."):
            with (
                self.subTest(quote),
                self.assertRaisesRegex(ValueError, "ambiguous_geography"),
            ):
                validate_market(self.company, {**self.offer, "quotes": [quote]})
        with self.assertRaisesRegex(ValueError, "ambiguous_geography"):
            validate_market(
                self.company, {**self.offer, "description": "Raum in Graz."}
            )
        with self.assertRaisesRegex(ValueError, "ambiguous_geography"):
            validate_market(
                self.company,
                {**self.offer, "description": "Raum in Graz.", "quotes": ["Delphi."]},
            )

    def test_one_market_can_apply_to_all_venues(self):
        for category in ("Meetingraum", "Meeting room", "Переговорная"):
            with self.subTest(category):
                offer = {"category": category, "quotes": ["Delphi."]}
                validate_market({"geography": ["Wien"]}, offer, "Wien?")
                with self.assertRaisesRegex(ValueError, "missing_geography"):
                    validate_market({"geography": [], "language": "de"}, offer)

    def test_remote_services_do_not_need_a_city(self):
        for category in (
            "Online studio",
            "SaaS",
            "Онлайн-курс",
            "Virtual meeting room",
        ):
            with self.subTest(category):
                validate_market(
                    {"geography": []}, {"category": category}, "Which service?"
                )

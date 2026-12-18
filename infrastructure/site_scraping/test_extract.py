import unittest
from itertools import product

from infrastructure.site_scraping import PageError
from infrastructure.site_scraping._extract import MAX_TEXT, extract


def html(markup):
    return extract(markup.encode(), "text/html", None, "https://example.org/")["text"]


class ExtractTests(unittest.TestCase):
    def test_table_keeps_headers_and_empty_cells(self):
        markup = """
            <h1>Mica</h1><table><caption>Rates</caption>
            <thead><tr><th>Studio</th><th>Per hour</th><th>Per day</th></tr></thead>
            <tbody><tr><td>Lake</td><td><strong>€72</strong></td><td></td></tr>
            <tr><td>Hill</td><td>&nbsp;</td><td>€96</td></tr></tbody>
            </table><p>Tax included.</p>"""
        self.assertEqual(
            html(markup),
            "Mica\nRates\nStudio | Per hour | Per day\nLake | €72 | —\n"
            "Hill | — | €96\nTax included.",
        )

    def test_all_27_sparse_price_layouts_are_distinct(self):
        results = set()
        for locations in product(range(3), repeat=3):
            rows = []
            for name, price, location in zip("ABC", ("€1", "€2", "€3"), locations):
                cells = ["", "", ""]
                cells[location] = price
                rows.append(f"<tr><th>{name}<td>" + "<td>".join(cells))
            # Optional HTML closing tags are intentionally absent.
            results.add(html("<table>" + "".join(rows) + "</table>"))
        self.assertEqual(len(results), 27)

    def test_nested_table_and_inline_blocks_stay_in_their_cell(self):
        markup = """<table><tr><td>Lake | Hill</td><td>
                <table><tr><th>Hour<th>Day<tr><td>€7<td>€19</table>
            </td><td><div>VAT</div><div>included</div></td>
            </tr><tr><td></td><td><br></td><td></td></tr></table>"""
        self.assertEqual(
            html(markup),
            r"Lake \| Hill | [Hour ¦ Day] [€7 ¦ €19] | VAT included" + "\n— | — | —",
        )

    def test_merged_cells_annotate_extent_without_expanding_untrusted_spans(self):
        markup = """<table><tr><th rowspan='2'>Studio<th colspan='2'>Rates
            <tr><th>Hour<th>Day<tr><td>Lake<td colspan='99999'>€7</table>"""
        self.assertEqual(
            html(markup),
            "[rowspan=2] Studio | [colspan=2] Rates\nHour | Day\nLake | [colspan=99999] €7",
        )

    def test_hidden_prices_do_not_shift_visible_columns_or_leak_nested_data(self):
        markup = """<table>
            <tr hidden><td>secret</td></tr>
            <tr><td>Lake</td>
            <td style="DISPLAY:none"><table><tr><td>€123</td></tr></table></td>
            <td><del><b aria-hidden="true">€234</b></del></td>
            <td>€72<ins hidden>€345</ins><script>€456</script></td></tr>
            </table>"""
        self.assertEqual(html(markup), "Lake | — | — | €72")

    def test_optional_cell_end_tags_do_not_hide_later_rows_or_the_next_product(self):
        markup = """<table><tr hidden><td>secret
            <tr><th>Lake<td hidden><table><tr><td>€999</table><td>€72
            <tr><th>Hill<td>€96<td hidden>secret</table><p>West</p>"""
        self.assertEqual(html(markup), "Lake | — | €72\nHill | €96 | —\nWest")

    def test_formatting_without_visible_data_is_not_a_page(self):
        with self.assertRaisesRegex(PageError, "empty_content"):
            html("<title>Only</title><table><tr><td><del></del><td>&nbsp;</table>")

    def test_price_revisions_keep_the_original_order_and_meaning(self):
        for tag, label in (
            ("del", "deleted"),
            ("s", "struck out"),
            ("strike", "struck out"),
        ):
            with self.subTest(tag=tag):
                markup = f"<{tag}><b>€129</b></{tag}><ins>€79</ins> per bag"
                self.assertEqual(
                    html(markup), f"[{label}: €129] [inserted: €79] per bag"
                )
        self.assertEqual(
            html("<ins>€129</ins><del>€79</del> per bag"),
            "[inserted: €129] [deleted: €79] per bag",
        )

    def test_truncation_notice_includes_formatting_in_character_limit(self):
        markup = "<p>" + "€" * (MAX_TEXT - 6) + "</p><p><del>€3</del><ins>€2</ins></p>"
        text = html(markup)
        self.assertEqual(len(text), MAX_TEXT)
        self.assertTrue(text.endswith("\n[GeoLab: page text truncated]"))

    def test_plain_text_is_not_interpreted_as_markup(self):
        source = b"Old <del>$20</del>\n A | B"
        self.assertEqual(
            extract(source, "text/plain", None, "https://example.org/")["text"], "Old <del>$20</del>\nA | B"
        )

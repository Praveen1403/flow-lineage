import json
import tempfile
import time
import unittest
from pathlib import Path

from openlineage.client.serde import Serde

from flowlineage.impact import impact
from flowlineage.linker import find_links
from flowlineage.openlineage import build_events
from flowlineage.reader import read_solution
from tests.test_impact import run
from tests.test_reader import CUSTOMIZATIONS, make_solution

# As in a real export: the file has no .js, and its name has lost its dots and slashes.
FILE = "WebResources/csa_formsincidentjs7CC4DBEB-C6AE-E911-A971-000D3AB3A84A"
SCRIPT = '''function onLoad(context) {
  var form = context.getFormContext();
  form.getAttribute("csa_title").addOnChange(check);
}
function check() { row.csa_title = title; }
'''


def export(text=SCRIPT, type_="3", path=FILE, **files):
    resource = (f"<WebResources><WebResource><Name>csa_/forms/incident.js</Name><WebResourceType>{type_}</WebResourceType>"
                f"<FileName>/{path}</FileName></WebResource></WebResources></ImportExportXml>")
    return make_solution(**{"customizations.xml": CUSTOMIZATIONS.replace("</ImportExportXml>", resource), FILE: text, **files})


def script_links(text):
    """{(table, column): where} for a script and two tables."""
    tables = [{"name": n, "entity_set_name": n + "s", "columns": [{"name": c} for c in columns]}
              for n, columns in (("x_order", ("x_total", "x_buyer", "name", "title")), ("account", ("name",)))]
    links = find_links({"apps": [], "flows": [], "environment_variables": [], "tables": tables,
                        "scripts": [{"name": "s.js", "file": "f", "text": text}]})["links"]
    assert {link["confidence"] for link in links} <= {"possible"}
    return {(link["target"], link["column"]): link["where"] for link in links}


class ReaderTest(unittest.TestCase):
    def test_script_is_found_by_its_type(self):
        solution = read_solution(export())
        self.assertEqual(solution["scripts"], [{"name": "csa_/forms/incident.js", "file": FILE, "text": SCRIPT}])
        self.assertEqual(solution["warnings"], [])

    def test_what_is_not_read_warns(self):
        for expected, data in (("web page", export(type_="1")),
                               ("is missing", export(**{FILE: None})),
                               ("not described", make_solution(**{FILE: SCRIPT})),
                               ("not UTF-8", export(SCRIPT.encode("utf-16")))):
            with self.subTest(expected):
                solution = read_solution(data)
                self.assertEqual(solution["scripts"], [])
                [warning] = solution["warnings"]
                self.assertIn(expected, warning)

    def test_style_sheets_and_images_stay_quiet(self):
        self.assertEqual(read_solution(export(type_="2"))["warnings"], [])


class LinkerTest(unittest.TestCase):
    def test_ways_to_name_a_column(self):
        for text in ('f.getAttribute("x_buyer")', "f.getControl('x_buyer')", "row._x_buyer_value", "row.x_buyer",
                     '{"x_Buyer@odata.bind": id}', "`?$filter=x_buyer eq ${id}`", r'"<attribute name=\"x_buyer\"/>"'):
            with self.subTest(text):
                self.assertEqual(script_links(text), {("x_order", "x_buyer"): "line 1"})

    def test_ordinary_words_need_quotes_or_a_query(self):
        self.assertEqual(script_links("var name = row.title; // the name"), {})
        both = {("x_order", "name"): "line 1", ("account", "name"): "line 1"}
        self.assertEqual(script_links('f.getAttribute("name")'), both)
        self.assertEqual(script_links('"?$select=accountid,name&$top=1"'), both)

    def test_tables(self):
        self.assertEqual(script_links('api.retrieveRecord("account", id);\napi.get("/x_orders")'),
                         {("account", ""): "line 1", ("x_order", ""): "line 2"})

    def test_part_of_a_longer_name_is_not_a_match(self):
        self.assertEqual(script_links('"x_total_old" + my_x_total + "x_totals"'), {})

    def test_lines_are_listed_once_and_cut_with_a_mark(self):
        self.assertEqual(script_links("x_total + x_total\n\nx_total"), {("x_order", "x_total"): "lines 1, 3"})
        self.assertEqual(script_links("x_total\n" * 50)["x_order", "x_total"], "lines 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, more")

    def test_hostile_text_takes_linear_time(self):
        start = time.perf_counter()
        for text in ("a" * 1_000_000, '"' * 1_000_000, "_" * 1_000_000, '"' + "a" * 1_000_000, "$select=" * 100_000,
                     "a_b\n" * 200_000):
            script_links(text)
        self.assertLess(time.perf_counter() - start, 10)


class OutputTest(unittest.TestCase):
    def test_impact_names_the_script_and_its_lines(self):
        lines, _ = impact(read_solution(export()), "csa_csincident.csa_title")
        start = lines.index("possible: 1")
        self.assertEqual(lines[start + 1:start + 3], [f"  script csa_/forms/incident.js  [{FILE}]", "    lines 3, 5"])
        self.assertIn("  scripts: names built at run time", "\n".join(lines))

    def test_every_command_takes_a_script(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "in.zip"
            path.write_bytes(export())
            self.assertIn("Scripts: 1\n  csa_/forms/incident.js", run("inventory", path)[1])
            self.assertIn(f"script_column   {FILE} -> csa_csincident . csa_title", run("links", path)[1])
            self.assertEqual(run("export", path, "-o", Path(folder) / "out")[0], 0)

    def test_export_lists_the_script_but_draws_nothing(self):
        events, warnings = build_events(read_solution(export()))
        [event] = [e for e in (json.loads(Serde.to_json(e)) for e in events) if e["job"]["name"] == "csa_/forms/incident.js"]
        self.assertFalse(event.get("inputs") or event.get("outputs"))
        [link] = event["job"]["facets"]["flowlineage_links"]["links"]
        self.assertEqual((link["confidence"], link["column"], link["where"]), ("possible", "csa_title", "lines 3, 5"))
        self.assertIn("csa_/forms/incident.js: dataverse/csa_csincident is only a possible use, not drawn", warnings)


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import json
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from flowlineage import reader
from flowlineage.cli import main
from flowlineage.reader import ReaderError, read_solution
from tests.score import needs_samples

SAMPLES = Path(__file__).parent.parent / "samples" / "pnp"
GUID = "1098292B-67F0-EF11-BE21-6045BD05AE4F"
FLOW = f"Workflows/log-telemetry-{GUID}.json"
SOLUTION = "<ImportExportXml><SolutionManifest><UniqueName>demo</UniqueName></SolutionManifest></ImportExportXml>"
CUSTOMIZATIONS = f"""<ImportExportXml>
 <Entities><Entity>
  <Name LocalizedName="Incident">csa_csIncident</Name>
  <EntityInfo><entity Name="csa_csIncident">
   <attributes><attribute PhysicalName="csa_Title">
     <Type>nvarchar</Type><LogicalName>csa_title</LogicalName>
     <displaynames><displayname description="Title"/></displaynames>
   </attribute></attributes>
   <EntitySetName>csa_csincidents</EntitySetName>
  </entity></EntityInfo>
 </Entity></Entities>
 <Workflows><Workflow WorkflowId="{{{GUID}}}" Name="log telemetry">
   <JsonFileName>/{FLOW}</JsonFileName></Workflow></Workflows>
 <CanvasApps><CanvasApp>
   <Name>csa_app</Name><DisplayName>My App</DisplayName>
   <DatabaseReferences>{{"default.cds":{{}}}}</DatabaseReferences>
   <DocumentUri>/CanvasApps/csa_app_DocumentUri.msapp</DocumentUri>
 </CanvasApp></CanvasApps>
</ImportExportXml>"""


def make_zip(files: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def make_solution(**changes) -> bytes:
    control = {"Name": "Screen1", "Rules": [], "Children": [
        {"Name": "Button1", "Rules": [{"Property": "OnSelect", "InvariantScript": "Flow.Run()"}],
         "DynamicProperties": [{"PropertyName": "FillPortions",
                                "Rule": {"Property": "FillPortions", "InvariantScript": "1"}}]}]}
    msapp = make_zip({
        # Backslashes, as Windows-written .msapp files may have.
        "Controls\\1.json": json.dumps({"TopParent": control}),
        "References\\DataSources.json": json.dumps({"DataSources": [{"Name": "Incidents"}]}),
    })
    files = {
        "[Content_Types].xml": "<Types/>",
        "solution.xml": SOLUTION,
        "customizations.xml": CUSTOMIZATIONS,
        FLOW: "\ufeff" + json.dumps({"properties": {"definition": {"triggers": {}, "actions": {}}}}),
        "CanvasApps/csa_app_DocumentUri.msapp": msapp,
    }
    files.update(changes)
    return make_zip({k: v for k, v in files.items() if v is not None})


class ReaderTest(unittest.TestCase):
    def test_reads_apps_flows_tables(self):
        solution = read_solution(make_solution())
        self.assertEqual(solution["warnings"], [])
        self.assertEqual(solution["name"], "demo")
        [app], [flow], [table] = solution["apps"], solution["flows"], solution["tables"]
        self.assertEqual((app["name"], app["display_name"]), ("csa_app", "My App"))
        self.assertEqual(app["data_sources"], [{"Name": "Incidents"}])
        self.assertEqual(app["database_references"], {"default.cds": {}})
        self.assertEqual({f["control"] for f in app["formulas"]}, {"Screen1/Button1"})
        self.assertEqual([(f["property"], f["formula"]) for f in app["formulas"]],
                         [("OnSelect", "Flow.Run()"), ("FillPortions", "1")])
        self.assertEqual((flow["name"], flow["id"]), ("log telemetry", GUID.lower()))
        self.assertEqual((table["name"], table["entity_set_name"]), ("csa_csincident", "csa_csincidents"))
        self.assertEqual(table["columns"], [{"name": "csa_title", "display_name": "Title", "type": "nvarchar"}])

    def test_damaged_zips(self):
        good = make_solution()
        broken = bytearray(make_zip({"solution.xml": SOLUTION, "customizations.xml": CUSTOMIZATIONS}))
        broken[50] ^= 0xFF  # inside the first entry's compressed data
        for data in (b"", b"not a zip", good[:len(good) // 2], bytes(broken)):
            with self.subTest(size=len(data)), self.assertRaises(ReaderError):
                read_solution(data)

    def test_damaged_app_and_not_a_solution(self):
        with self.assertRaisesRegex(ReaderError, "msapp"):
            read_solution(make_solution(**{"CanvasApps/csa_app_DocumentUri.msapp": b"junk"}))
        with self.assertRaisesRegex(ReaderError, "not an exported solution"):
            read_solution(make_zip({"Other/Solution.xml": SOLUTION}))

    def test_size_limit_counts_real_bytes_across_nested_zips(self):
        msapp = make_zip({"Controls/1.json": " " * 100_000})
        data = make_solution(**{"CanvasApps/csa_app_DocumentUri.msapp": msapp})
        with mock.patch.object(reader, "MAX_UNPACKED_BYTES", 50_000):
            with self.assertRaisesRegex(ReaderError, "unpacked size"):
                read_solution(data)

    def test_count_limits(self):
        for limit in ("MAX_APPS", "MAX_ENTRIES", "MAX_ZIP_BYTES"):
            with self.subTest(limit), mock.patch.object(reader, limit, 0):
                with self.assertRaises(ReaderError):
                    read_solution(make_solution())

    def test_doctype_refused(self):
        bomb = '<!DOCTYPE a [<!ENTITY x "boom">]><a>&x;</a>'
        for name in ("solution.xml", "customizations.xml"):
            for content in (bomb, bomb.encode("utf-16")):
                with self.subTest(name), self.assertRaisesRegex(ReaderError, "DOCTYPE"):
                    read_solution(make_solution(**{name: content}))

    def test_unknown_and_unreadable_parts_warn(self):
        solution = read_solution(make_solution(**{
            "Mystery/thing.bin": "x",
            "Workflows/old.xaml": "<x/>",
            FLOW: "{\n  oops",
        }))
        text = "\n".join(solution["warnings"])
        self.assertIn("Mystery/thing.bin: unknown part", text)
        self.assertIn("classic workflow", text)
        self.assertRegex(text, r"log-telemetry.*line 2 column 3")
        self.assertEqual(solution["flows"], [])

    def test_copilot_parts_give_one_warning(self):
        [warning] = read_solution(make_solution(**{
            "bots/x/bot.xml": "<bot/>", "botcomponents/y/data": "",
            "Assets/botcomponent_workflowset.xml": "<x/>"}))["warnings"]
        self.assertIn("3 files", warning)

    def test_missing_files_warn(self):
        solution = read_solution(make_solution(**{FLOW: None, "CanvasApps/csa_app_DocumentUri.msapp": None}))
        self.assertEqual(len(solution["warnings"]), 2, solution["warnings"])

    def test_cli(self):
        with mock.patch("flowlineage.cli.read_solution", lambda _: read_solution(make_solution())):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["inventory", "x.zip"]), 0)
        self.assertIn("Flows: 1\n  log telemetry", out.getvalue())
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(main(["inventory", "no-such-file.zip"]), 1)
        self.assertIn("error:", err.getvalue())


@needs_samples
class SampleTest(unittest.TestCase):
    """Counts made by hand, against the real zips in samples/pnp/."""

    EXPECTED = {  # path: (apps, flows, tables, app formulas)
        "contoso-school/ContosoSchool.zip": (1, 2, 1, 751),
        "incident-reporting/incident-reporting.zip": (1, 1, 2, 2765),
        "sharepoint-site-assistant/SharePointSiteAssistant.zip": (1, 1, 1, 2775),
        "term-buddy/termbuddy.zip": (1, 2, 2, 2350),
    }

    def test_samples(self):
        for name, expected in self.EXPECTED.items():
            with self.subTest(name):
                solution = read_solution(SAMPLES / name)
                [app] = solution["apps"]
                self.assertEqual((1, len(solution["flows"]), len(solution["tables"]),
                                  len(app["formulas"])), expected)
                self.assertTrue(app["data_sources"])
                self.assertEqual(len(solution["warnings"]), "termbuddy" in name)
                data = (SAMPLES / name).read_bytes()
                with self.assertRaisesRegex(ReaderError, "not a readable zip"):
                    read_solution(data[:len(data) // 2])


if __name__ == "__main__":
    unittest.main()

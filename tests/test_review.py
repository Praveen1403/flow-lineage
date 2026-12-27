"""Findings of an independent review, on small made-up exports. No sample files needed."""

import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from flowlineage import reader
from flowlineage.cli import _safe, main
from flowlineage.impact import ImpactError, impact
from flowlineage.linker import _expressions
from flowlineage.openlineage import build_events
from flowlineage.reader import ReaderError, read_solution
from tests.test_linker import ORDERS, action, app_links, dataverse, flow_links
from tests.test_openlineage import events, names
from tests.test_reader import CUSTOMIZATIONS, FLOW, make_solution, make_zip

DATAVERSE = "shared_commondataserviceforapps"


def columns(links):
    return {(confidence, column, where) for confidence, _, column, where in links if column}


def solution(actions=None, triggers=None, tables=()):
    flow = {"id": "1", "name": "f", "file": "f.json", "connection_references": {},
            "definition": {"triggers": triggers or {}, "actions": actions or {}}}
    return {"name": "s", "apps": [], "flows": [flow], "tables": list(tables), "scripts": [], "environment_variables": [], "warnings": []}


def table(name, shown, **cols):
    return {"name": name, "display_name": shown, "entity_set_name": name + "s",
            "columns": [{"name": n, "display_name": d} for n, d in cols.items()]}


def run(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(map(str, args)))
    return code, out.getvalue(), err.getvalue()


class DataverseParameterTest(unittest.TestCase):
    def test_trigger_columns_and_filter(self):
        trigger = action(DATAVERSE, "SubscribeWebhookTrigger", **{
            "subscriptionRequest/entityname": "x_order", "subscriptionRequest/message": 4, "subscriptionRequest/scope": 4,
            "subscriptionRequest/filteringattributes": "x_total, x_gone",
            "subscriptionRequest/filterexpression": "contains(x_note,'x_total') and _ownerid_value ne null"})
        links, warnings = flow_links({}, {"T": trigger})
        base = "T inputs/parameters/subscriptionRequest/"
        self.assertEqual(columns(links), {
            ("certain", "x_total", base + "filteringattributes"), ("possible", "x_gone", base + "filteringattributes"),
            ("certain", "x_note", base + "filterexpression"), ("certain", "ownerid", base + "filterexpression")})
        self.assertEqual(warnings, [])

    def test_file_column_and_item_object(self):
        links, warnings = flow_links({
            "D": dataverse("GetEntityFileImageFieldContent", recordId="1", size="full", fileImageFieldName="x_note"),
            "U": dataverse("UpdateEntityFileImageFieldContent", recordId="1", fileImageFieldName="x_note", item="@body('X')"),
            "C": dataverse("CreateRecordWithOrganization", organization="o", item={"x_total": 1, "x_note": ""})})
        self.assertEqual({k[1:] for k in columns(links)}, {
            ("x_note", "D inputs/parameters/fileImageFieldName"), ("x_note", "U inputs/parameters/fileImageFieldName"),
            ("x_total", "C inputs/parameters/item/x_total"), ("x_note", "C inputs/parameters/item/x_note")})
        self.assertEqual(warnings, [])

    def test_what_is_not_read_warns(self):
        for parameters in ({"somethingNew": "x_note"}, {"item": "@outputs('X')"}, {"$expand": "x_a($select=x_note)"},
                           {"$filter": "@variables('f')"}, {"$filter": "@{variables('col')} eq 1"},
                           {"$filter": "x_customer/x_city eq 'a'"}, {"$select": "x_total,@{variables('col')}"},
                           {"actionName": "x_Do", "item/x_total": 1}, {"fileImageFieldName": "@variables('c')"},
                           {"$filter": "Microsoft.Dynamics.CRM.In(PropertyNames=['x_note'])"}):
            with self.subTest(parameters):
                self.assertEqual(len(flow_links({"A": dataverse("ListRecords", **parameters)})[1]), 1)
        for name, call in (("no table", action(DATAVERSE, "GetRelevantRows", search="x")),
                           ("unknown connector", {"inputs": {"host": {"connectionName": []}, "parameters": {}}})):
            with self.subTest(name):
                self.assertEqual(len(flow_links({"A": call})[1]), 1)

    def test_values_and_alternate_keys_do_not_confuse_the_filter(self):
        links, warnings = flow_links({
            "A": dataverse("ListRecords", **{"$filter": "x_note eq @{variables('v')} and x_total gt 2020-01-01T10:00:00Z and "
                           "x_total ne a1b2c3d4-0000-0000-0000-a1b2c3d4e5f6 or "
                           "Microsoft.Dynamics.CRM.LastXDays(PropertyName='ownerid',PropertyValue=3)"}),
            "B": dataverse("GetItem", recordId="x_note='a'")})
        self.assertEqual({k[:2] for k in columns(links)}, {("certain", c) for c in ("x_note", "x_total", "ownerid")})
        self.assertIn(("certain", "x_note", "B inputs/parameters/recordId"), columns(links))
        self.assertEqual(warnings, [])

    def test_parameter_default_is_not_printed_as_a_table(self):
        call = action(DATAVERSE, "GetItem", entityName="@parameters('p')")
        links, warnings = flow_links({"A": call}, parameters={"p": {"type": "String", "defaultValue": "made-up-private"}})
        self.assertEqual((links, len(warnings)), (set(), 1))
        self.assertNotIn("made-up-private", str(warnings))
        links, _ = flow_links({"A": call}, parameters={"p": {"type": "String", "defaultValue": "x_orders"}})
        self.assertEqual({k[1] for k in links}, {"x_order"})


class FlowWalkTest(unittest.TestCase):
    def test_every_nested_branch(self):
        def use(column):
            return {"actions": {column: {"type": "Compose", "inputs": f"@outputs('G')?['body/{column}']"}}}
        links, _ = flow_links({"G": dataverse("GetItemWithOrganization"),
                               "S": {"type": "Switch", "cases": {"a": use("x_total")}, "default": use("x_note")},
                               "I": {"type": "If", **use("ownerid"), "else": use("x_else")}})
        self.assertEqual({k[1] for k in columns(links)}, {"x_total", "x_note", "ownerid", "x_else"})

    def test_row_operations_with_and_without_organization(self):
        for operation in ("GetItem", "CreateRecord", "UpdateRecord", "UpdateOnlyRecord"):
            for suffix in ("", "WithOrganization"):
                with self.subTest(operation + suffix):
                    links, _ = flow_links({"G": dataverse(operation + suffix), "C": {"inputs": "@outputs('G')?['body/x_note']"}})
                    self.assertIn(("certain", "x_note", "C inputs"), columns(links))

    def test_dot_style_and_filter_array(self):
        rows = "@outputs('L')?['body/value']"
        links, warnings = flow_links({
            "Loop2": {"type": "Foreach", "foreach": "@body('F2')", "actions": {"C": {"inputs": "@items('Loop2')?['x_note']"}}},
            "F2": {"type": "Query", "inputs": {"from": "@body('F1')", "where": "@equals(item()?['ownerid'], 1)"}},
            "F1": {"type": "Query", "inputs": {"from": rows, "where": "@equals(item()?['x_total'], 1)"}},
            "L": dataverse("ListRecords"), "G": dataverse("GetItem"),
            "D": {"inputs": "@outputs('G').body.x_note"}, "E": {"inputs": "@{first(body('F1'))?.x_total}"}})
        self.assertEqual({k[1:] for k in columns(links)}, {
            ("x_note", "C inputs"), ("ownerid", "F2 inputs/where"), ("x_total", "F1 inputs/where"),
            ("x_note", "D inputs"), ("x_total", "E inputs")})
        self.assertEqual(warnings, [])

    def test_loops_that_are_not_followed_warn(self):
        body = {"C": {"inputs": "@item()?['x_note']"}}
        for source in ("@outputs('L')?['body/value']", "@take(outputs('L')?['body/value'], 5)"):
            with self.subTest(source):
                _, warnings = flow_links({"L": dataverse("ListRecords"),
                                          "Loop": {"type": "Foreach", "foreach": source, "actions": body}})
                self.assertEqual(len(warnings), 1)

    def test_trigger_metadata_is_not_a_column(self):
        trigger = action(DATAVERSE, "SubscribeWebhookTrigger", **{"subscriptionRequest/entityname": "other"})
        links, _ = flow_links({"C": {"inputs": "@triggerOutputs()?['body/SdkMessage'] @{1}"},
                               "D": {"inputs": "@triggerOutputs()?['body/name']"}}, {"T": trigger})
        self.assertEqual({k[1] for k in columns(links)}, {"name"})

    def test_unclosed_expressions_take_linear_time(self):
        start = time.perf_counter()
        self.assertEqual(len(list(_expressions("x" + "@{" * 40_000))), 1)
        flow_links({"L": dataverse("ListRecords", **{"$filter": "x_note" + " @{" * 40_000})})
        self.assertLess(time.perf_counter() - start, 5)
        self.assertEqual(list(_expressions("a @{b('}')} @@{c} @{d}")), ["b('}')", "d"])


class AppTest(unittest.TestCase):
    def test_gallery_over_a_variable_or_named_formula(self):
        for items, formula in (("colRows", "ClearCollect(colRows, Orders)"), ("varRows", "Set(varRows, Orders)"),
                               ("Filter(colRows, true)", "Collect(colRows, Orders)"), ("If(varX, Customers, varRows)",
                               "Set(varRows, Orders); Set(varX, true)")):
            with self.subTest(items):
                links = app_links({"S/b.OnSelect": formula, "S/g.Items": items, "S/g/t.Text": "ThisItem.Total",
                                   "S/x.Text": "g.Selected.Note"})
                self.assertIn(("possible", "x_order", "x_total", "S/g/t.Text"), links)
                self.assertIn(("possible", "x_order", "x_note", "S/x.Text"), links)
        links = app_links({"App.Formulas": "nfA = 1; nfRows = Filter(Orders, true);", "S/g.Items": "nfRows",
                           "S/g/t.Text": "ThisItem.Total", "S/x.Text": "First(Customers).City & nfRows.Note"})
        self.assertIn(("possible", "x_order", "x_total", "S/g/t.Text"), links)
        self.assertIn(("possible", "x_order", "x_note", "S/x.Text"), links)

    def test_a_filter_value_does_not_widen_the_gallery(self):
        links = app_links({"S/b.OnSelect": "Set(varX, 1)", "S/g.Items": "Filter(Orders, Total = varX)", "S/g/t.Text": "ThisItem.City"})
        self.assertNotIn("x_city", {k[2] for k in links})

    def test_combo_box_columns(self):
        links = app_links({"S/c.Items": "Orders", "S/c.DisplayFields": '["Total"]', "S/c.SearchFields": '["x_note"]'})
        self.assertLessEqual({("possible", "x_order", "x_total", "S/c.DisplayFields"),
                              ("possible", "x_order", "x_note", "S/c.SearchFields")}, links)

    def test_card_in_a_form_over_a_variable_is_only_possible(self):
        links = app_links({"S/b.OnSelect": "Set(varF, Orders)", "S/f.DataSource": "varF", "S/f/c.DataField": '"x_note"'}, [ORDERS])
        self.assertEqual({k for k in links if k[2]}, {("possible", "x_order", "x_note", "S/f/c.DataField")})

    def test_column_of_a_collection_is_not_a_certain_table(self):
        links = app_links({"S/b.OnSelect": "ClearCollect(col, Orders)", "S/t.Text": "Concat(col, Customers)"})
        self.assertIn(("possible", "x_customer", "", "S/t.Text"), links)
        self.assertNotIn(("certain", "x_customer", "", "S/t.Text"), links)

    def test_this_record_and_variables(self):
        links = app_links({"S/a.Items": "Filter(Orders, ThisRecord.Total > 1)", "S/b.OnSelect": "Set(varR, 1)",
                           "S/x.Text": "varR.Note"})
        self.assertIn(("possible", "x_order", "x_total", "S/a.Items"), links)
        self.assertIn(("possible", "x_order", "x_note", "S/x.Text"), links)

    def test_submit_form_links_the_button(self):
        links = app_links({"S/f.DataSource": "Orders", "S/b.OnSelect": "SubmitForm(f)"})
        self.assertIn(("certain", "x_order", "", "S/b.OnSelect"), links)
        links = app_links({"S/f.DataSource": "If(varX, Orders, Customers)", "S/b.OnSelect": "SubmitForm(f)"})
        self.assertEqual({k for k in links if k[3] == "S/b.OnSelect"},
                         {("possible", "x_order", "", "S/b.OnSelect"), ("possible", "x_customer", "", "S/b.OnSelect")})

    def test_sharepoint_address_is_cleaned(self):
        docs = {"Name": "Docs", "Type": "ConnectedDataSourceInfo", "ApiId": "/apis/shared_sharepointonline",
                "DatasetName": "https://user:made-up@h/sites/a?sig=made-up#made-up", "TableName": "t"}
        self.assertEqual({k[1] for k in app_links({"S/a.Items": "Docs"}, [docs])}, {"https://h/sites/a/t"})
        links, _ = flow_links({"G": action("shared_sharepointonline", "GetItems", dataset=docs["DatasetName"], table="t")})
        self.assertEqual({k[1] for k in links}, {"https://h/sites/a/t"})


class ImpactTest(unittest.TestCase):
    TABLES = [table("x_a", "Order", description="Notes", x_desc="Description"), table("x_b", "Customer")]

    def test_logical_and_shown_name_that_differ_are_ambiguous(self):
        with self.assertRaisesRegex(ImpactError, r"--logical[^$]*x_a\.description[^$]*x_a\.x_desc"):
            impact(solution(tables=self.TABLES), "x_a.Description")
        for name in ("description", "x_desc"):
            self.assertIn(f" . {name} (", impact(solution(tables=self.TABLES), f"x_a.{name}", logical=True)[0][0])
        self.assertIn(" . description (", impact(solution(tables=self.TABLES), "x_a.notes")[0][0])

    def test_entity_set_name(self):
        self.assertIn("x_a (Order) . x_desc", impact(solution(tables=self.TABLES), "x_as.x_desc")[0][0])

    def test_warnings_stay_unless_they_name_another_table(self):
        calls = {"Read_the_SharePoint_copy": action(DATAVERSE, "GetItem", entityName="@variables('t')"),
                 "B": action(DATAVERSE, "GetItem", entityName="other"),
                 "C": action("shared_sharepointonline", "GetItems", dataset="@variables('s')", table="x")}
        lines, warnings = impact(solution(calls, tables=self.TABLES), "x_a")
        self.assertIn("No uses found.", lines)
        self.assertEqual(len(warnings), 1)
        self.assertIn("Read_the_SharePoint_copy", warnings[0])


class CliTest(unittest.TestCase):
    CALL = {"G\x1b[31m": action(DATAVERSE, "ListRecords", entityName="csa_csincidents", somethingNew="x")}

    def export(self, folder):
        path = Path(folder) / "in.zip"
        path.write_bytes(make_solution(**{FLOW: json.dumps(
            {"properties": {"definition": {"triggers": {}, "actions": self.CALL}}})}))
        return path

    def test_terminal_codes_are_cleaned(self):
        self.assertEqual(_safe("a\x1b[31m\r\n\u202eb"), "a?[31m???b")
        with tempfile.TemporaryDirectory() as folder:
            path = self.export(folder)
            for args in (["links"], ["impact", "csa_csincident"], ["impact", "none\x1b"]):
                with self.subTest(args):
                    self.assertNotIn("\x1b", "".join(run(args[0], path, *args[1:])[1:]))

    def test_saved_output_keeps_every_name(self):
        name = "செயலி"
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")  # what Windows gives output saved to a file
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out):
            path = Path(folder) / "in.zip"
            path.write_bytes(make_solution(**{"customizations.xml": CUSTOMIZATIONS.replace("My App", name)}))
            self.assertEqual(main(["inventory", str(path)]), 0)
        out.flush()
        self.assertIn(name, out.buffer.getvalue().decode("utf-8"))

    def test_warnings_reach_the_output_of_every_command(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.export(folder)
            for args in (["links"], ["impact", "csa_csincident"], ["impact", "csa_csincident.none"],
                         ["export", "-o", Path(folder) / "out"]):
                with self.subTest(args):
                    self.assertIn("warning: " + FLOW, run(args[0], path, *args[1:])[2])

    def test_export_does_not_overwrite_the_solution(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.export(folder)
            before = path.read_bytes()
            self.assertEqual(run("export", path, "-o", path)[0], 1)
            self.assertEqual(path.read_bytes(), before)


class ReaderLimitTest(unittest.TestCase):
    def test_limits_before_parsing(self):
        for limit, size in (("MAX_JSON_BYTES", 10), ("MAX_VALUES", 20)):
            with self.subTest(limit), mock.patch.object(reader, limit, size):
                with self.assertRaisesRegex(ReaderError, f"raise {limit} in reader.py"):
                    read_solution(make_solution())

    def test_values_are_counted_over_the_whole_export(self):
        junk = {f"Workflows/{i}.json": "[" + "[]," * 400 + "1]" for i in range(3)}
        with mock.patch.object(reader, "MAX_VALUES", 1000):
            read_solution(make_solution(**{"Workflows/0.json": junk["Workflows/0.json"]}))
            with self.assertRaisesRegex(ReaderError, "MAX_VALUES"):
                read_solution(make_solution(**junk))

    def test_long_control_paths_are_skipped_with_a_warning(self):
        control = {"Name": "end"}
        for _ in range(30):
            control = {"Name": "n" * 100, "Children": [control]}
        msapp = make_zip({"Controls/1.json": json.dumps({"TopParent": control}),
                          "References/DataSources.json": '{"DataSources": []}'})
        found = read_solution(make_solution(**{"CanvasApps/csa_app_DocumentUri.msapp": msapp}))
        self.assertIn("character limit", "".join(found["warnings"]))


class DirectionTest(unittest.TestCase):
    def test_app_functions(self):
        for formula, reads, writes in (
                ("Remove(Orders, varX)", 0, 1), ("RemoveIf(Orders, true)", 0, 1), ("UpdateIf(Orders, true, {Total: 1})", 0, 1),
                ("Collect(Orders, {Total: 1})", 0, 1), ("Patch([@Orders], varX, {Total: 1})", 0, 1),
                ("Patch(Orders, Defaults(Orders), {Total: 1})", 0, 1), ("Patch(Orders, First(Orders), {Total: 1})", 1, 1),
                ("CountRows(Orders)", 1, 0)):
            with self.subTest(formula):
                app = events([("S/b", "OnSelect", formula)])[0]["app"]
                self.assertEqual(("x_order" in names(app, "inputs"), "x_order" in names(app, "outputs")), (reads, writes))

    def test_flow_operations(self):
        for operation, side in (("GetItem", "inputs"), ("ListRecords", "inputs"), ("CreateRecord", "outputs"),
                                ("UpdateOnlyRecord", "outputs"), ("DeleteRecord", "outputs"),
                                ("PostItem", "outputs"), ("PatchItem", "outputs")):
            with self.subTest(operation):
                built, warnings = events(actions={"A": action(DATAVERSE, operation, entityName="x_orders")})
                flow = built["flow"]
                self.assertFalse([w for w in warnings if w.startswith("flow: the export does not say")])
                self.assertEqual({s for s in ("inputs", "outputs") if names(flow, s)}, {side})

    def test_possible_links_are_never_drawn(self):
        app = events([("S/f", "DataSource", "If(varX, Orders, Customers)"), ("S/b", "OnSelect", "SubmitForm(f)")])[0]["app"]
        self.assertEqual(names(app, "outputs"), set())
        self.assertIn("possible", {x["confidence"] for x in app["job"]["facets"]["flowlineage_links"]["links"]})

    def test_bad_sharepoint_address(self):
        flow = solution({"G": action("shared_sharepointonline", "GetItems", dataset="https://[bad", table="t")})
        [event] = build_events(flow)[0]
        self.assertEqual([d.name for d in event.inputs], ["https://[bad/t"])


if __name__ == "__main__":
    unittest.main()

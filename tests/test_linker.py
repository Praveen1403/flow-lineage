import contextlib
import copy
import io
import json
import random
import unittest

from flowlineage.cli import main
from flowlineage.linker import _tokens, find_links
from flowlineage.reader import read_solution
from tests.score import ROOT, needs_samples, score
from tests.test_reader import make_solution


def table_source(name, logical, columns, lookups=()):
    metadata = {"Attributes": [{"LogicalName": c} for c in columns], "ManyToOneRelationships": [
        {"ReferencingAttribute": c, "ReferencedEntity": t, "ReferencingEntityNavigationPropertyName": n}
        for c, t, n in lookups]}
    return {"Name": name, "Type": "NativeCDSDataSourceInfo", "LogicalName": logical, "EntitySetName": logical + "s",
            "NativeCDSDataSourceInfoNameMapping": columns,
            "TableDefinition": json.dumps({"EntityMetadata": json.dumps(metadata)})}


ORDERS = table_source("Orders", "x_order", {"x_total": "Total", "x_customer": "Customers", "x_note": "Note"},
                      [("x_customer", "x_customer", "x_Customer")])
CUSTOMERS = table_source("Customers", "x_customer", {"x_city": "City"})


def app_links(formulas, sources=(ORDERS, CUSTOMERS)):
    """formulas: {"control path.Property": formula}. Data source declarations are left out."""
    app = {"name": "app", "file": "app.msapp", "data_sources": list(sources), "formulas": [
        {"file": "1.json", "control": k.rpartition(".")[0], "property": k.rpartition(".")[2], "formula": v}
        for k, v in formulas.items()]}
    found = find_links({"apps": [app], "flows": [], "tables": [], "scripts": [], "environment_variables": []})
    return {(x["confidence"], x["target"], x["column"], x["where"]) for x in found["links"] if x["file"] == "1.json"}


def flow_links(actions, triggers=None, parameters=None, variables=()):
    flow = {"id": "1", "name": "f", "file": "f.json", "connection_references": {},
            "definition": {"triggers": triggers or {}, "actions": actions, "parameters": parameters or {}}}
    table = {"name": "x_order", "entity_set_name": "x_orders",
             "columns": [{"name": n} for n in ("x_total", "x_note", "ownerid")]}
    found = find_links({"apps": [], "flows": [flow], "tables": [table], "scripts": [], "environment_variables": list(variables)})
    return {(x["confidence"], x["target"], x["column"], x["where"]) for x in found["links"]}, found["warnings"]


def action(api, operation, **parameters):
    return {"type": "OpenApiConnection", "inputs": {
        "host": {"apiId": f"/providers/x/apis/{api}", "operationId": operation}, "parameters": parameters}}


def dataverse(operation, **parameters):
    return action("shared_commondataserviceforapps", operation, entityName="x_orders", **parameters)


class AppTest(unittest.TestCase):
    def test_tokens_leave_out_comments_and_keep_strings_apart(self):
        tokens = _tokens('A // Orders\n/* Orders */ & "Orders ""x"" // y" & \'My \'\'T\' & $"Orders {B & "}"} {{C}} D" & E')
        self.assertEqual([t for k, t in tokens if k == "name"], ["A", "My 'T", "B", "E"])
        self.assertEqual([t for k, t in tokens if k == "string"], ['Orders "x" // y', "}"])

    def test_no_match_in_strings_comments_or_fields(self):
        self.assertEqual(app_links({"S/a.Text": '"Orders Total" // Orders.Total',
                                    "S/b.Text": "{Orders: 1, Total: 2}", "S/c.Text": "x.Orders"}), set())

    def test_table_and_column(self):
        self.assertEqual(app_links({"S/a.Items": 'Search(Filter(Orders, Total > 1), "Note", "x_note")'}), {
            ("certain", "x_order", "", "S/a.Items"), ("possible", "x_order", "x_total", "S/a.Items"),
            ("possible", "x_order", "x_note", "S/a.Items")})

    def test_lookup_reaches_the_other_table(self):
        self.assertIn(("possible", "x_customer", "x_city", "S/a.Items"),
                      app_links({"S/a.Items": 'Filter(Orders, Customers.City = "x")'}))

    def test_name_that_may_be_a_column_is_not_a_certain_table(self):
        links = app_links({"S/a.Items": "Filter(Orders, Customers = varC)"})
        self.assertIn(("possible", "x_customer", "", "S/a.Items"), links)
        self.assertNotIn(("certain", "x_customer", "", "S/a.Items"), links)

    def test_this_item_and_card(self):
        links = app_links({"S/g.Items": "Orders", "S/g/t.Text": "ThisItem.Total", "S/h.Items": "[1]", "S/h/t.Text": "ThisItem.Total",
                           "S/f.DataSource": "Orders", "S/f/c.DataField": '"x_note"',
                           "S/x.Text": "g.Selected.Note", "S/y.Text": "g.Note"})
        self.assertEqual({k for k in links if k[2]}, {
            ("possible", "x_order", "x_total", "S/g/t.Text"), ("certain", "x_order", "x_note", "S/f/c.DataField"),
            ("possible", "x_order", "x_note", "S/x.Text")})

    def test_unsupported_source_warns(self):
        app = {"name": "a", "file": "a", "formulas": [], "data_sources": [{"Name": "Q", "Type": "SqlThing"}]}
        found = find_links({"apps": [app], "flows": [], "tables": [], "scripts": [], "environment_variables": []})
        self.assertEqual((found["links"], len(found["warnings"])), ([], 1))


class FlowTest(unittest.TestCase):
    def test_rows_through_loop_index_and_select(self):
        links, _ = flow_links({
            "L": dataverse("ListRecords", **{"$filter": "x_note eq 'x_total' and _ownerid_value ne null"}),
            "Loop": {"type": "Foreach", "foreach": "@outputs('L')?['body/value']", "actions": {
                "C": {"type": "Compose", "inputs": "@items('Loop')?['x_total']"}}},
            "D": {"type": "Compose", "inputs": "@body('L')?['value'][0]?['x_note']"},
            "S": {"type": "Select", "inputs": {"from": "@body('L')?['value']", "select": "@item()?['x_note']"}},
            "E": {"type": "Compose", "inputs": "body('L')?['value'][0]?['x_note'] @{concat('body(''L'')', 1)}"}})
        self.assertEqual({k[2:] for k in links if k[2]}, {
            ("x_note", "L inputs/parameters/$filter"), ("ownerid", "L inputs/parameters/$filter"),
            ("x_total", "C inputs"), ("x_note", "D inputs"), ("x_note", "S inputs/select")})
        self.assertEqual({k[0] for k in links}, {"certain"})

    def test_unknown_field_of_a_known_table_is_only_possible(self):
        links, _ = flow_links({"G": dataverse("GetItem"), "C": {"inputs": "@outputs('G')?['body/x_gone']"}})
        self.assertIn(("possible", "x_order", "x_gone", "C inputs"), links)

    def test_sharepoint_list_through_environment_variables(self):
        parameters = {"Site (s)": {"defaultValue": "https://old", "metadata": {"schemaName": "s"}},
                      "List (l)": {"defaultValue": "Docs", "metadata": {"schemaName": "l"}}}
        get = action("shared_sharepointonline", "GetItems", dataset="@parameters('Site (s)')", table="@parameters('List (l)')")
        links, _ = flow_links({"G": get}, parameters=parameters, variables=[
            {"name": "s", "value": "https://new/"}, {"name": "l", "value": None}])
        self.assertEqual(links, {("certain", "https://new/Docs", "", "G inputs/parameters/table")})

    def test_run_time_names_warn_and_do_not_link(self):
        links, warnings = flow_links({
            "A": action("shared_commondataserviceforapps", "GetItem", entityName="@variables('t')"),
            "B": action("shared_sharepointonline", "GetItems", dataset="@variables('s')", table="x"),
            "C": action("shared_sql", "GetItems", table="x")})
        self.assertEqual((links, len(warnings)), (set(), 3))


@needs_samples
class SampleTest(unittest.TestCase):
    def test_certain_links_match_the_labels(self):
        for path in sorted((ROOT / "labels").glob("*.tsv")):
            with self.subTest(path.stem):
                result = score(path.stem)["certain"]
                self.assertTrue(result["right"])
                self.assertEqual((result["missed"], result["invented"]), ([], []))

    def test_odd_shapes_do_not_crash(self):
        """The export is untrusted: swap random values for other types."""
        pick = random.Random(1)
        for path in sorted((ROOT / "samples" / "pnp").glob("*/*.zip")):
            original = read_solution(path)
            for _ in range(30):
                solution = copy.deepcopy(original)
                raw = [solution["flows"][0]["definition"], solution["flows"][0], *solution["apps"][0]["data_sources"]]
                for _ in range(15):
                    node = pick.choice(raw)
                    while True:
                        keys = [k for k in (node if isinstance(node, dict) else range(len(node)))
                                if k not in ("Name", "id", "file", "name", "definition")]
                        if not keys:
                            break
                        key = pick.choice(keys)
                        if isinstance(node[key], (dict, list)) and node[key] and pick.random() < 0.8:
                            node = node[key]
                            continue
                        node[key] = pick.choice([None, 1, [], {}, ["x"], {"a": []}, "@"])
                        break
                find_links(solution)

    def test_cli(self):
        [path] = (ROOT / "samples" / "pnp" / "contoso-school").glob("*.zip")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["links", str(path)]), 0)
        self.assertIn("cr6fd_parents . cr6fd_email", out.getvalue())
        self.assertIn("8 links: 6 certain, 2 possible", out.getvalue())


class EnvironmentVariableTest(unittest.TestCase):
    def test_reader_returns_current_value_then_default(self):
        folder = "environmentvariabledefinitions/"
        xml = ('<environmentvariabledefinition schemaname="{}"><defaultvalue>old</defaultvalue>'
               '<displayname default="Site"/><parameterkey>dataset</parameterkey><type>100000004</type>'
               '</environmentvariabledefinition>')
        solution = read_solution(make_solution(**{
            folder + "a/environmentvariabledefinition.xml": xml.format("a"),
            folder + "a/environmentvariablevalues.json":
                json.dumps({"environmentvariablevalues": {"environmentvariablevalue": {"value": "new"}}}),
            folder + "b/environmentvariabledefinition.xml": xml.format("b"),
            folder + "b/environmentvariablevalues.json": "[]"}))
        self.assertEqual([(v["name"], v["value"], v["parameter_key"]) for v in solution["environment_variables"]],
                         [("a", "new", "dataset"), ("b", "old", "dataset")])
        self.assertEqual(len(solution["warnings"]), 1)


if __name__ == "__main__":
    unittest.main()

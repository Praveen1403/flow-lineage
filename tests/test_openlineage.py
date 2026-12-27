import json
import unittest

from openlineage.client.serde import Serde

from flowlineage.openlineage import build_events
from tests.score import ROOT, needs_samples
from tests.test_linker import CUSTOMERS, ORDERS, action


def events(formulas=(), actions=None):
    app = {"name": "app", "file": "app.msapp", "data_sources": [ORDERS, CUSTOMERS], "formulas": [
        {"file": "1.json", "control": c, "property": p, "formula": f} for c, p, f in formulas]}
    flow = {"id": "1", "name": "flow", "file": "f.json", "connection_references": {},
            "definition": {"triggers": {}, "actions": actions or {}}}
    built, warnings = build_events({"name": "s", "apps": [app], "flows": [flow], "tables": [],
                                    "scripts": [], "environment_variables": [], "warnings": []})
    return {e["job"]["name"]: e for e in (json.loads(Serde.to_json(x)) for x in built)}, warnings


def names(event, side):
    return {d["name"] for d in event.get(side, [])}


class DirectionTest(unittest.TestCase):
    def test_app_reads_and_writes(self):
        built, _ = events([("S/g", "Items", "Customers"), ("S/b", "OnSelect", "Patch(Orders, {Total: 1})")])
        self.assertEqual((names(built["app"], "inputs"), names(built["app"], "outputs")),
                         ({"x_customer"}, {"x_order"}))
        built, _ = events([("S/f", "DataSource", "Orders"), ("S/b", "OnSelect", "SubmitForm(f)")])
        self.assertEqual(names(built["app"], "outputs"), {"x_order"})
        self.assertIn("x_order", names(built["app"], "inputs"))

    def test_flow_operations_and_lookup(self):
        def call(operation, **parameters):
            return action("shared_commondataserviceforapps", operation, **parameters)
        built, _ = events(actions={
            "U": call("UpdateRecord", entityName="x_orders", **{"item/x_Customer@odata.bind": "x_customers(1)"}),
            "H": action("shared_sharepointonline", "HttpRequest", dataset="https://h/sites/a?sig=hidden",
                        **{"parameters/method": "GET"})})
        self.assertEqual(names(built["flow"], "outputs"), {"x_order"})
        self.assertEqual(names(built["flow"], "inputs"), {"x_customer", "sites/a"})
        self.assertNotIn("hidden", json.dumps([built["flow"]["inputs"], built["flow"]["outputs"]]))

    def test_possible_is_listed_but_not_drawn(self):
        built, warnings = events([("S/a", "Items", "Filter(Orders, Customers = varC)")])
        self.assertEqual(names(built["app"], "inputs"), {"x_order", "x_customer"})  # both declared
        links = built["app"]["job"]["facets"]["flowlineage_links"]["links"]
        self.assertIn("possible", {x["confidence"] for x in links})
        app = {"name": "a", "file": "a", "formulas": [{"file": "1", "control": "S", "property": "Items",
               "formula": "Filter(Orders, Customers.City = 1)"}], "data_sources": [ORDERS]}
        built, _ = build_events({"name": "s", "apps": [app], "flows": [], "tables": [],
                                 "scripts": [], "environment_variables": [], "warnings": []})
        self.assertEqual([d.name for d in built[0].inputs], ["x_order"])


@needs_samples
class SampleTest(unittest.TestCase):
    def test_incident_reporting_chain_goes_through_the_table(self):
        from flowlineage.reader import read_solution
        [path] = (ROOT / "samples" / "pnp" / "incident-reporting").glob("*.zip")
        app, flow = build_events(read_solution(path))[0]
        self.assertIn("csa_csincident", [d.name for d in app.outputs])
        self.assertEqual({d.name for d in flow.inputs}, {"csa_csincident", "team"})
        self.assertEqual([d.name for d in flow.outputs], ["csa_csincident"])
        self.assertNotIn("inputFacets", Serde.to_json(flow))  # Marquez answers 500 to it


if __name__ == "__main__":
    unittest.main()

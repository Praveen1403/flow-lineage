import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from flowlineage.cli import main
from flowlineage.impact import ImpactError, impact
from flowlineage.linker import find_links
from flowlineage.reader import read_solution
from tests.score import ROOT, needs_samples
from tests.test_linker import action


def run(*args) -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(list(map(str, args)))
    return code, out.getvalue()


def sample(folder):
    [path] = (ROOT / "samples" / "pnp" / folder).glob("*.zip")
    return path


def table(name, shown, *columns):
    return {"name": name, "display_name": shown, "entity_set_name": name + "s",
            "columns": [{"name": n, "display_name": d} for n, d in columns]}


class ImpactTest(unittest.TestCase):
    SOLUTION = {"apps": [], "flows": [], "scripts": [], "environment_variables": [], "tables": [
        table("x_a", "Order", ("x_state", "Status"), ("x_reason", "Status")),
        table("x_b", "Order")]}

    def test_names_logical_display_and_ambiguous(self):
        for query in ("x_a.x_state", "X_A.X_STATE"):
            self.assertIn("x_a (Order) . x_state (Status)", impact(self.SOLUTION, query)[0][0])
        for query, choices in (("Order", ("x_a", "x_b")), ("x_a.status", ("x_a.x_state", "x_a.x_reason"))):
            with self.assertRaises(ImpactError) as caught:
                impact(self.SOLUTION, query)
            for choice in choices:
                self.assertIn(choice, str(caught.exception))

    @needs_samples
    def test_unknown_differs_from_unused(self):
        path = sample("incident-reporting")
        for query in ("nothing", "nothing.x", "Incident.nothing"):
            code, out = run("impact", path, query)
            self.assertEqual(code, 1)
            self.assertIn("unknown", out)
        code, out = run("impact", path, "incident.bcc")
        self.assertEqual(code, 0)
        self.assertIn("No uses found.", out)

    @needs_samples
    def test_hand_checked_column(self):
        """Read from the raw export by hand, not from the linker."""
        code, out = run("impact", sample("incident-reporting"), "incidents.location")
        self.assertEqual(code, 0)
        certain, possible = out.split("\npossible: ")
        self.assertIn("certain: 4\n", certain)
        self.assertIn("screen ReportIncident\n    frm_incident/Location_DataCard1.DataField", certain)
        for name in ("Send_an_email_(V2)", "Send_an_email_(V2)_2", "Send_an_email_(V2)_3"):
            self.assertIn(f"flow Incident Assignment, action {name}  [", certain)
        self.assertTrue(possible.startswith("3\n"))
        for name in ("MaxLength", "DisplayName", "Default"):
            self.assertIn(f"frm_incident/Location_DataCard1.{name}", possible)
        self.assertIn("Compose", out)


class SecretTest(unittest.TestCase):
    def test_secret_types_never_become_a_link_target(self):
        hidden = "made-up-hidden-value"
        parameters = {"a": {"type": "SecureString", "defaultValue": hidden},
                      "b": {"type": "String", "defaultValue": hidden, "metadata": {"schemaName": "s"}}}
        flow = {"id": "1", "name": "f", "file": "f.json", "connection_references": {}, "definition": {
            "triggers": {}, "parameters": parameters, "actions": {
                key: action("shared_commondataserviceforapps", "GetItem", entityName=f"@parameters('{key}')")
                for key in parameters}}}
        found = find_links({"apps": [], "flows": [flow], "tables": [], "scripts": [], "environment_variables": [
            {"name": "s", "type": "100000005", "value": hidden}]})
        self.assertEqual(found["links"], [])
        self.assertNotIn(hidden, str(found))

    @needs_samples
    def test_no_default_or_variable_value_in_any_output(self):
        """Values are read at run time, so no secret is written here."""
        for path in sorted((ROOT / "samples" / "pnp").glob("*/*.zip")):
            solution = read_solution(path)
            values = [p.get("defaultValue") for f in solution["flows"]
                      for p in f["definition"].get("parameters", {}).values()]
            # Data source variables name SharePoint sites and lists, which links must show.
            values += [v["value"] for v in solution["environment_variables"]
                       if v["parameter_key"] not in ("dataset", "table")]
            values = [v for v in values if isinstance(v, str) and len(v) >= 8]

            outputs = [run("inventory", path)[1], run("links", path)[1]]
            queries = {x["target"] + (f".{x['column']}" if x["column"] else "")
                       for x in find_links(solution)["links"] if x["kind"] != "app_flow"}
            outputs += [run("impact", path, q)[1] for q in sorted(queries) + ["no_such_table"]]
            with tempfile.TemporaryDirectory() as folder:
                events = Path(folder) / "events.jsonl"
                outputs.append(run("export", path, "-o", str(events))[1])
                outputs.append(events.read_text())
            for number, value in enumerate(values):
                leaked = any(value in output for output in outputs)
                self.assertFalse(leaked, f"{path.stem}: secret candidate #{number} is in the output")


if __name__ == "__main__":
    unittest.main()

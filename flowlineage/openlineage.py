"""Turn links into design-time OpenLineage events: one JobEvent per app, flow and script.

Only `certain` links become inputs and outputs, so a viewer never draws a guess. Every link,
`possible` ones included, is listed with its confidence in the job facet "flowlineage_links".

The export does not name a direction, so it is read from what each link does:
    flow  the operation of each action that names a table: Get*/List*/triggers read; Create*/Update*/Delete*/Post*/Patch* write;
          SharePoint HttpRequest follows its method. Anything else is shown as read ("assumed").
    app   Patch, Remove, RemoveIf, UpdateIf, Collect, ClearCollect and SubmitForm write their
          first argument. Any other use in a formula reads. A data source no formula uses is read.

Never put parameter values or formulas into an event: they can hold secrets.
"""

import re
from datetime import datetime, timezone
from importlib.metadata import version
from urllib.parse import urlsplit

import attr
from openlineage.client.event_v2 import InputDataset, Job, JobEvent, OutputDataset
from openlineage.client.facet_v2 import JobFacet, job_type_job

from flowlineage.linker import _actions, _get, _sources, _tokens, find_links

PRODUCER = f"urn:flowlineage:{version('flowlineage')}"
_WRITE_FUNCTIONS = {"Patch", "Remove", "RemoveIf", "UpdateIf", "Collect", "ClearCollect", "SubmitForm"}


@attr.define
class FlowlineageLinksJobFacet(JobFacet):
    links: list[dict] = attr.field(factory=list)


def _app_writes(app: dict, sources: dict) -> tuple[dict, dict]:
    """(data source -> [write places], data source -> {places that also or only read it})."""
    forms = {}  # form control name -> data source name
    for formula in app["formulas"]:
        if formula["property"] == "DataSource":
            names = [t for k, t in _tokens(formula["formula"]) if k == "name" and t in sources]
            if names:
                forms[formula["control"].rpartition("/")[2]] = names[0]
    writes, reads = {}, {}
    for formula in app["formulas"]:
        tokens = [t for t in _tokens(formula["formula"]) if t[1] not in ("[", "@", "]")]  # [@Orders] is Orders
        where = f"{formula['control']}.{formula['property']}"
        written = []
        for (kind, text), bracket, (_, first) in zip(tokens, tokens[1:], tokens[2:]):
            if kind == "name" and text in _WRITE_FUNCTIONS and bracket == ("op", "("):
                if text == "SubmitForm":
                    if first in forms:
                        writes.setdefault(forms[first], []).append(where)
                elif first in sources:
                    writes.setdefault(first, []).append(where)
                    written.append(first)
        for name in sources:
            # Defaults(Orders) gives an empty record to create a row from: nothing is read.
            defaults = sum(t[0] == ("name", "Defaults") and t[2] == ("name", name)
                           for t in zip(tokens, tokens[1:], tokens[2:]))
            if sum(t == ("name", name) for t in tokens) > written.count(name) + defaults:
                reads.setdefault(name, set()).add(where)
    return writes, reads


def _flow_direction(link: dict, actions: dict, triggers: set, own: dict) -> tuple[str, bool]:
    """("read" or "write", True if the operation says so)."""
    name, _, path = link["where"].partition(" ")
    if path.endswith("@odata.bind") and link["target"] != own.get(name):
        return "read", True  # a lookup points at this table, its rows are not changed
    operation = str(_get(actions.get(name), "inputs", "host", "operationId"))
    if operation == "HttpRequest":
        method = str(_get(actions[name], "inputs", "parameters", "parameters/method")).upper()
        return ("read" if method == "GET" else "write"), method in {"GET", "POST", "PUT", "PATCH", "DELETE"}
    if name in triggers or operation.startswith(("Get", "List")):
        return "read", True
    if operation.startswith(("Create", "Update", "Delete", "Post", "Patch")):
        return "write", True
    return "read", False


def _dataset(target: str, sharepoint: bool) -> tuple[str, str]:
    if not sharepoint:
        return "dataverse", target
    try:
        url = urlsplit(target)
    except ValueError:  # such as https://[bad
        return "sharepoint://unknown", target
    # Only host and path: Marquez splits node ids on ":".
    return f"sharepoint://{url.hostname}", url.path.strip("/") or "/"


def build_events(solution: dict) -> tuple[list[JobEvent], list[str]]:
    """Return (events, linker warnings plus what the events cannot show)."""
    found = find_links(solution)
    links, warnings = found["links"], list(found["warnings"])
    namespace = "powerplatform." + re.sub(r"[^\w.-]", "_", solution["name"] or "solution")
    sharepoint = {l["target"] for l in links if l["kind"].endswith("sharepoint")}
    now = datetime.now(timezone.utc).isoformat()

    jobs = {}  # link source -> (job name, job type)
    for kind, items in (("CANVAS_APP", solution["apps"]), ("CLOUD_FLOW", solution["flows"]),
                        ("SCRIPT", solution["scripts"])):
        for item in items:
            key = item["name"] if kind == "CANVAS_APP" else item["file"]
            name = item["name"]
            if name in {n for n, _ in jobs.values()}:
                name = f"{name} ({item['file']})"
            jobs[key] = (name, kind)

    usage = {key: {} for key in jobs}  # link source -> {target: {"read"/"write": True if stated}}
    notes = {key: [] for key in jobs}

    def use(source, target, direction, stated=True):
        ways = usage[source].setdefault(target, {})
        ways[direction] = stated or ways.get(direction, False)

    for app in solution["apps"]:
        sources = _sources(app, solution, [])
        data = {n: s for n, s in sources.items() if s["kind"] != "flow"}
        writes, reads = _app_writes(app, data)
        certain = [l for l in links if l["source"] == app["name"] and l["confidence"] == "certain"
                   and l["kind"] != "app_flow"]
        for target in dict.fromkeys(l["target"] for l in certain):
            names = [n for n, s in data.items() if s["target"] == target]
            places = {l["where"] for l in certain if l["target"] == target}
            written = False
            for name in names:
                if places & set(writes.get(name, ())):
                    use(app["name"], target, "write")
                    written = True
                if places & reads.get(name, set()):
                    use(app["name"], target, "read")
            if target not in usage[app["name"]]:
                use(app["name"], target, "read", written)  # declared, how it is used is not stated

    for flow in solution["flows"]:
        actions = _actions(flow["definition"])
        triggers = _get(flow["definition"], "triggers")
        triggers = set(triggers) if isinstance(triggers, dict) else set()
        own = {}  # action -> the table it works on
        mine = [l for l in links if l["source"] == flow["file"]]
        for link in mine:
            action, _, path = link["where"].partition(" ")
            if path == "inputs/parameters/entityName":
                own[action] = link["target"]
        for link in mine:
            # Column links add no edge: each sits on a table link, and reading the id of a row
            # the flow has just created is not a read of the table.
            if link["confidence"] == "certain" and link["kind"] != "flow_column":
                direction, stated = _flow_direction(link, actions, triggers, own)
                use(flow["file"], link["target"], direction, stated)

    for link in links:
        if link["kind"] == "app_flow":
            target = jobs.get(link["target"], (link["target"], ""))[0]
            warnings.append(f"{jobs[link['source']][0]} calls flow {target}: listed in the facet, "
                            "but a design-time event cannot draw a job-to-job edge")
        else:
            space, dataset = _dataset(link["target"], link["target"] in sharepoint)
            target = f"{space}/{dataset}"
        notes[link["source"]].append({
            "confidence": link["confidence"], "kind": link["kind"], "target": target,
            "column": link["column"], "file": link["file"], "where": link["where"]})

    events = []
    for key, (name, kind) in jobs.items():
        inputs, outputs = [], []
        for target, ways in usage[key].items():
            space, dataset = _dataset(target, target in sharepoint)
            if "read" in ways:
                # None leaves the key out. Marquez 0.50.0 answers 500 to "inputFacets": {} on a JobEvent.
                inputs.append(InputDataset(space, dataset, inputFacets=None))
                if not ways["read"]:
                    warnings.append(f"{name}: the export does not say if {dataset} is read or written, "
                                    "shown as read")
            if "write" in ways:
                outputs.append(OutputDataset(space, dataset, outputFacets=None))
        for note in dict.fromkeys(n["target"] for n in notes[key] if n["confidence"] == "possible"):
            if not any(n["target"] == note and n["confidence"] == "certain" for n in notes[key]):
                warnings.append(f"{name}: {note} is only a possible use, not drawn")
        facets = {
            "jobType": job_type_job.JobTypeJobFacet(
                processingType="BATCH", integration="POWER_PLATFORM", jobType=kind, producer=PRODUCER),
            "flowlineage_links": FlowlineageLinksJobFacet(links=notes[key], producer=PRODUCER),
        }
        events.append(JobEvent(eventTime=now, producer=PRODUCER, job=Job(namespace, name, facets),
                               inputs=inputs, outputs=outputs))
    return events, list(dict.fromkeys(warnings))

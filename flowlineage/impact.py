"""Answer "what uses this table or column?" from the linker's links."""

import re

from flowlineage.linker import _sources, find_links

NOT_FOLLOWED = """Not followed:
  apps: columns named on their own inside a formula over a collection or variable, columns of what a function
    returns for one, component properties, and column names in strings other than those README.md lists
  flows: columns reached through variables, Compose, Parse JSON or Select results, or a whole row passed on,
    column names built at run time, and calls that do not use the Dataverse or SharePoint connector
  scripts: names built at run time or passed in by a form, and names without "_" that are not in quotes or in
    $select, $filter, $orderby or $expand"""
# The linker's warnings that are about one table, or only about SharePoint.
_ABOUT_TABLE = re.compile(r": (?:table|columns of) '([^']*)'(?: is| are) not described in this export, [^:]*$")
_ABOUT_SHAREPOINT = re.compile(r": (?:the SharePoint (?:site|list) is only known|columns of a SharePoint list)[^:]*$")


class ImpactError(Exception):
    """The table or column is unknown or ambiguous."""


def _tables(solution: dict, links: list) -> dict:
    """Link target -> {"logical": names, "shown": names, "sets": names, "columns": {column: shown names}}."""
    tables = {}

    def table(target):
        return tables.setdefault(target, {"logical": {target}, "shown": set(), "sets": set(), "columns": {}})

    for item in solution["tables"]:
        entry = table(item["name"])
        entry["shown"].add(item["display_name"])
        entry["sets"].add(item["entity_set_name"])
        for column in item["columns"]:
            entry["columns"].setdefault(column["name"], set()).add(column["display_name"])
    for app in solution["apps"]:
        for name, source in _sources(app, solution, []).items():
            if source["kind"] == "flow":
                continue
            entry = table(source["target"])
            entry["shown"].add(name)
            entry["sets"].add(source["set_name"])
            if source["kind"] == "sharepoint":
                entry["logical"].add(source["target"].rpartition("/")[2])
            for shown, column in source["columns"].items():
                entry["columns"].setdefault(column, set()).add(shown)
    for link in links:
        if link["kind"] != "app_flow":
            entry = table(link["target"])
            if link["column"]:
                entry["columns"].setdefault(link["column"], set())
    return tables


def _match(query: str, names: dict, logical: bool) -> list:
    """names: key -> (logical names, other names). Every match counts, so a name used twice is ambiguous."""
    query = query.casefold()
    return [key for key, (own, other) in names.items()
            if query and query in {str(n).casefold() for n in (own if logical else own | other)}]


def _describe(name: str, shown: set) -> str:
    others = sorted(str(s) for s in shown if s != name)
    return f"{name} ({', '.join(others)})" if others else name


def _resolve(query: str, tables: dict, logical: bool) -> tuple[str, str]:
    """(target, column or "") for "<table>[.<column>]". Names may hold dots, so try every split."""
    names = {target: (t["logical"], t["shown"] | t["sets"]) for target, t in tables.items()}
    splits = [(query, None)] if _match(query, names, logical) else []
    splits += [(query[:i], query[i + 1:]) for i, c in enumerate(query) if c == "." and _match(query[:i], names, logical)]
    if not splits:
        known = "".join(f"\n  {_describe(n, t['shown'])}" for n, t in sorted(tables.items()))
        raise ImpactError(f"unknown table in {query!r}. Tables in this export:{known}")

    found, failed = {}, []
    for table_query, column_query in splits:
        for target in _match(table_query, names, logical):
            if column_query is None:
                found[target, ""] = None
                continue
            columns = tables[target]["columns"]
            matches = _match(column_query, {c: ({c}, shown) for c, shown in columns.items()}, logical)
            found.update({(target, column): None for column in matches})
            if not matches:
                failed.append(f"unknown column {column_query!r} in table {target!r}"
                              + ("" if columns else ": the export does not describe its columns"))
    if not found:
        raise ImpactError("; ".join(dict.fromkeys(failed)))
    if len(found) > 1:
        choices = "".join(
            f"\n  {target}" + (f".{column}" if column else "")
            + f"  ({', '.join(sorted(map(str, tables[target]['columns'][column] if column else tables[target]['shown'])))})"
            for target, column in found)
        raise ImpactError(f"{query!r} is ambiguous. Add --logical and use one of:{choices}")
    return next(iter(found))


def _relevant(warning: str, target: str) -> bool:
    """Drop only the warnings that are clearly about something else."""
    if _ABOUT_SHAREPOINT.search(warning) and "://" not in target:
        return False
    table = _ABOUT_TABLE.search(warning)
    return not table or table[1] == target


def _group(link: dict, apps: dict, files: dict) -> tuple[str, str]:
    """(heading, line): the app screen, flow action or script, and the place inside it."""
    where, file = link["where"], link["file"]
    if link["kind"].startswith("flow_"):
        action, _, path = where.partition(" ")
        return f"flow {files.get(link['source'], link['source'])}, action {action}  [{file}]", path
    if link["kind"].startswith("script_"):
        return f"script {files.get(link['source'], link['source'])}  [{file}]", where
    app = f"app {apps.get(link['source'], link['source'])}"
    if file == "References/DataSources.json":
        return f"{app}, data sources", f"{where}  [{file}]"
    control = where.rpartition(".")[0]
    kind = "component" if file.lower().startswith("components/") else "screen"
    screen = control.partition("/")[0]
    return f"{app}, {kind} {screen}", f"{where.removeprefix(screen).lstrip('/.')}  [{file}]"


def impact(solution: dict, query: str, logical: bool = False) -> tuple[list[str], list[str]]:
    """Return (output lines, relevant warnings). logical: match logical names only. Raises ImpactError."""
    found = find_links(solution)
    tables = _tables(solution, found["links"])
    target, column = _resolve(query, tables, logical)
    of_table = [link for link in found["links"] if link["target"] == target and link["kind"] != "app_flow"]
    uses = [link for link in of_table if not column or link["column"] == column]

    apps = {a["name"]: a.get("display_name", a["name"]) for a in solution["apps"]}
    files = {f["file"]: f["name"] for f in solution["flows"] + solution["scripts"]}
    title = _describe(target, tables[target]["shown"])
    if column:
        title += " . " + _describe(column, tables[target]["columns"][column])
    lines = [f"Impact of {title}"]
    for confidence in ("certain", "possible"):
        groups = {}
        for link in uses:
            if link["confidence"] == confidence:
                heading, line = _group(link, apps, files)
                if link["column"] and not column:
                    line += f"  column {link['column']}"
                groups.setdefault(heading, []).append(line)
        lines += ["", f"{confidence}: {sum(map(len, groups.values()))}"]
        for heading, places in groups.items():
            lines.append(f"  {heading}")
            lines += [f"    {place}" for place in places]
    if not uses:
        lines += ["", "No uses found."]
    others = sum(not link["column"] for link in of_table)
    if column and others:
        lines += ["", f"The table itself is used in {others} places that may not name this column: "
                      f"impact {target}"]
    lines += ["", *NOT_FOLLOWED.split("\n")]
    return lines, [w for w in found["warnings"] if _relevant(w, target)]

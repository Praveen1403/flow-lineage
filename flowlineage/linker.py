"""Find links between the apps, flows, scripts, tables and SharePoint lists of one solution.

Pure functions over what reader.read_solution returns. A link is a flat dict:
    confidence  "certain": the export states it. "possible": a name in an app formula or a script.
    kind        app_flow, app_table, app_sharepoint, app_column,
                flow_table, flow_sharepoint, flow_column, script_table, script_column
    source      app name, or flow or script file
    target      flow file, table logical name, or SharePoint "<site>/<list>" (or only "<site>")
    column      logical column name for the *_column kinds, else ""
    file        file the link was found in (for apps, inside the .msapp)
    where       data source name, "<control path>.<property>", "<action> <path in the action>"
                or "lines <numbers>"

What is not followed is listed in impact.NOT_FOLLOWED, which every impact answer prints.
"""

import json
import re

_TOKEN = re.compile(
    r"""(?P<skip>//[^\n]*|/\*.*?(?:\*/|\Z)|\s+)|(?P<string>"(?:[^"]++|"")*+"?)"""
    r"""|(?P<quoted>'[^']*+(?:''[^']*+)*+')|(?P<name>[^\W\d]\w*)|(?P<number>\d[\w.]*)|(?P<op>.)""", re.S)
_TEXT = re.compile(r'(?:[^"{]++|""|\{\{)*+')  # the plain part of $"text {formula}"
# Functions that take a column name as a string.
_STRING_COLUMNS = {"Search", "SortByColumns", "DataSourceInfo", "AddColumns", "DropColumns",
                   "ShowColumns", "RenameColumns", "GroupBy", "Ungroup"}
_COLUMN_LISTS = {"DisplayFields", "SearchFields"}  # combo box properties such as ["x_name"]
_NOT_DATA = {"OptionSetInfo", "ViewInfo", "StaticDataSourceInfo", "CollectionDataSourceInfo"}

_INDEX = r"(?:\s*\??\[\s*(?:'[^']*'|\d+)\s*\]|\s*\??\.\s*[^\W\d]\w*)"  # ?['body/name'], [0] or .name
_STEP = re.compile(r"\[\s*'?([^'\]]*)'?\s*\]|\.\s*(\w+)")
# A reference such as outputs('Get_row')?['body/name'], or a string to step over.
_ROW_REF = re.compile(
    r"(?<![\w.])(?:(?P<pick>first|last)\(\s*)?"
    r"(?P<call>triggerOutputs|triggerBody|outputs|body|items|item)\(\s*(?:'(?P<name>[^']*+(?:''[^']*+)*+)')?\s*\)"
    rf"(?P<path>{_INDEX}*)(?(pick)\s*\)(?P<rest>{_INDEX}*))"
    r"|'[^']*+(?:''[^']*+)*+'")
_PARAMETER = re.compile(r"@(\{)?parameters\('((?:[^']|'')+)'\)(?(1)\})")
_ROW_OPERATIONS = {"GetItem", "CreateRecord", "UpdateRecord", "UpdateOnlyRecord",
                   "SubscribeWebhookTrigger", "ListRecords"}
# "++" and "*+" keep no way back: a long hostile text then costs neither time nor memory.
_EXPRESSION = re.compile(r"(?<!@)@\{((?:[^'}]++|'[^']*+(?:''[^']*+)*+')*+)\}?")
# Dataverse parameters that name no column. Any other one that is not read gives a warning.
# https://learn.microsoft.com/connectors/commondataserviceforapps/ lists them, triggers without the prefix.
_NO_COLUMNS = {"entityName", "recordId", "organization", "partitionId", "size", "$top", "$skiptoken",
               "x-ms-file-name", "x-ms-odata-metadata-full", "MSCRM.IncludeMipSensitivityLabel",
               *(f"subscriptionRequest/{k}" for k in ("entityname", "message", "scope", "postponeuntil", "runas"))}
_COLUMN_TEXTS = {"$filter", "$orderby", "$select",
                 "subscriptionRequest/filteringattributes", "subscriptionRequest/filterexpression"}
_ODATA_WORDS = {"eq", "ne", "gt", "ge", "lt", "le", "and", "or", "not", "in", "null", "true", "false", "asc", "desc",
                "PropertyName", "PropertyValue", "PropertyValue1", "PropertyValue2", "PropertyValues"}
_ODATA_VALUE = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b|'[^']*+(?:''[^']*+)*+'", re.I)
# What the trigger adds to the row it returns.
_NOT_COLUMNS = {"sdkmessage", "iteminternalid", "rowversion"}
# Names in a script: any word with "_", but an ordinary word such as name only in quotes or in an OData query.
_SCRIPT_NAMES = re.compile(
    r"""\$(?:select|filter|orderby|expand)=[^&"`\n]*+|["'`]\w++\\?["'`]|(?<!\w)\w*_\w*""")
_MAX_LINES = 10  # line numbers listed for one name in one script


def find_links(solution: dict) -> dict:
    """Return {"links": [link], "warnings": [str]}, without duplicates, in reading order."""
    links, warnings = {}, []  # a dict keeps the first of equal links and their order

    def add(confidence, kind, source, target, file, where, column=""):
        key = (kind, source, target, column, file, where)
        if links.get(key) != "certain":
            links[key] = confidence

    apps = [(app, _sources(app, solution, warnings)) for app in solution["apps"]]
    tables = _table_index(solution, apps)
    for app, sources in apps:
        _app_links(app, sources, add)
    for flow in solution["flows"]:
        _flow_links(flow, solution, tables, add, warnings)
    for script in solution["scripts"]:
        _script_links(script, tables, add)
    names = ("kind", "source", "target", "column", "file", "where")
    return {"links": [{"confidence": c, **dict(zip(names, key))} for key, c in links.items()],
            "warnings": list(dict.fromkeys(warnings))}


def _get(value, *keys):
    """Nested lookup that gives None as soon as the untrusted data has another shape."""
    for key in keys:
        value = value.get(key) if isinstance(value, dict) and isinstance(key, str) else None
    return value


def _logical(name: str) -> str:
    """Dataverse writes a lookup column as _ownerid_value in some places."""
    name = name.lower()
    return name[1:-6] if name.startswith("_") and name.endswith("_value") else name


def _address(site: str) -> str:
    """A SharePoint address without the user, password and query string it could carry: it is printed."""
    return re.sub(r"^(\w+:/*)?[^/]*@", r"\1", re.split(r"[?#]", site)[0]).rstrip("/")


# --- Apps ---------------------------------------------------------------------------------

def _sources(app: dict, solution: dict, warnings: list[str]) -> dict:
    """Data source name -> {kind, target, columns, lookups, navigation, set_name}.

    columns maps every name a formula may use to the real column name.
    """
    flows = {flow["id"]: flow["file"] for flow in solution["flows"]}
    solution_columns = {t["name"]: {c["name"] for c in t["columns"]} for t in solution["tables"]}
    sources = {}
    for data in app["data_sources"]:
        name, type_ = data["Name"], str(data.get("Type"))
        source = {"kind": None, "columns": {}, "lookups": {}, "navigation": {}, "set_name": ""}
        if type_ == "NativeCDSDataSourceInfo" and isinstance(data.get("LogicalName"), str):
            source.update(kind="table", target=data["LogicalName"].lower(),
                          set_name=str(data.get("EntitySetName") or "").lower())
            try:
                metadata = json.loads(json.loads(data["TableDefinition"])["EntityMetadata"])
                known = {a["LogicalName"] for a in metadata["Attributes"]}
                for relation in metadata.get("ManyToOneRelationships") or []:
                    column = relation["ReferencingAttribute"]
                    source["lookups"].setdefault(column, set()).add(relation["ReferencedEntity"])
                    source["navigation"][relation["ReferencingEntityNavigationPropertyName"].lower()] = column
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                warnings.append(f"{app['file']}: table definition of {name!r} is unreadable, "
                                "its lookup columns are not followed")
                known = solution_columns.get(source["target"])
            mapping = data.get("NativeCDSDataSourceInfoNameMapping")
            for column, shown in (mapping.items() if isinstance(mapping, dict) else ()):
                # A lookup can be listed under its navigation name, such as createdby_csa_csincident.
                real = source["navigation"].get(column.lower()) or _logical(column)
                if known is None or real in known:  # the rest are relationships
                    source["columns"][column] = source["columns"][str(shown)] = real
        elif type_ == "ConnectedDataSourceInfo" and str(data.get("ApiId")).endswith("/shared_sharepointonline"):
            mapping = data.get("ConnectedDataSourceInfoNameMapping")
            mapping = mapping if isinstance(mapping, dict) else {}
            source.update(kind="sharepoint",
                          target=f"{_address(str(data.get('DatasetName')))}/{data.get('TableName')}",
                          columns={**{str(shown): c for c, shown in mapping.items()}, **{c: c for c in mapping}})
        elif type_ == "ServiceInfo":
            if not data.get("WorkflowEntityId"):
                continue  # another connector, such as Office 365: no table and no flow
            flow_id = str(data["WorkflowEntityId"]).lower()
            if flow_id not in flows:
                warnings.append(f"{app['file']}: {name!r} calls a flow that is not in this export")
            source.update(kind="flow", target=flows.get(flow_id, flow_id))
        elif type_ in _NOT_DATA:
            continue
        else:
            warnings.append(f"{app['file']}: data source {name!r} of type {type_!r} is not supported, not linked")
            continue
        sources[name] = source
    return sources


def _option_sets(app: dict, sources: dict) -> dict:
    """Option set display name -> [(data source name, column)]. It breaks if the column goes."""
    found = {}
    for data in app["data_sources"]:
        if data.get("Type") != "OptionSetInfo":
            continue
        references = _get(data, "OptionSetReference")
        pairs = [(_get(r, "OptionSetReferenceEntityName"), _get(r, "OptionSetReferenceColumnName"))
                 for r in (references.values() if isinstance(references, dict) else ())]
        pairs = pairs or [(data.get("RelatedEntityName"), data.get("RelatedColumnInvariantName"))]
        found[str(data.get("DisplayName"))] = [(s, c) for s, c in pairs
                                               if isinstance(s, str) and s in sources and isinstance(c, str)]
    return found


def _tokens(formula: str) -> list[tuple[str, str]]:
    """Split a Power Fx formula into (kind, text): name, string, number or op. No comments."""
    tokens, position = [], 0
    in_text = False
    depths = []  # for each open {formula} inside a $"text", the braces open in it
    while position < len(formula):
        if in_text:
            position = _TEXT.match(formula, position).end()
            if formula[position:position + 1] == "{":
                depths.append(0)
                tokens.append(("op", "("))  # keeps names on both sides apart
            in_text = False
            position += 1
            continue
        if formula.startswith('$"', position):
            in_text = True
            position += 2
            continue
        match = _TOKEN.match(formula, position)
        position, kind, text = match.end(), match.lastgroup, match.group()
        if text == "{" and depths:
            depths[-1] += 1
        elif text == "}" and depths:
            if depths[-1] == 0:
                depths.pop()
                tokens.append(("op", ")"))
                in_text = True
                continue
            depths[-1] -= 1
        if kind == "quoted":
            tokens.append(("name", text[1:-1].replace("''", "'")))
        elif kind == "string":
            tokens.append(("string", text[1:].removesuffix('"').replace('""', '"')))
        elif kind != "skip":
            tokens.append((kind, text))
    return tokens


def _bare_names(tokens: list) -> set[str]:
    """Names that are not after a dot and not a record field such as {Name: 1}."""
    padded = [("", "")] + tokens + [("", "")]
    return {text for before, (kind, text), after in zip(padded, padded[1:], padded[2:])
            if kind == "name" and before[1] != "." and after != ("op", ":")}


def _defined_names(tokens: list, data) -> set[str]:
    """Variables, record fields and aliases that a formula defines. Collect(Orders, ...) adds rows to a data source."""
    names, depth = set(), 0
    for i, (kind, text) in enumerate(tokens):
        depth += (text in "([{") - (text in ")]}") if kind == "op" else 0
        if text == "=" and depth == 0 and i and tokens[i - 1][0] == "name" and tokens[i - 2:i - 1] in ([], [("op", ";")]):
            names.add(tokens[i - 1][1])  # a named formula in App.Formulas
        if kind != "name":
            continue
        before = [t[1] for t in tokens[max(0, i - 2):i]]
        if (tokens[i + 1:i + 2] == [("op", ":")] or before[-1:] == ["As"]
                or text not in data and before in (["Set", "("], ["Collect", "("], ["ClearCollect", "("])):
            names.add(text)
    return names


def _app_links(app: dict, sources: dict, add) -> None:
    name = app["name"]
    for source_name, source in sources.items():
        add("certain", f"app_{source['kind']}", name, source["target"],
            "References/DataSources.json", source_name)

    data = {n: s for n, s in sources.items() if s["kind"] != "flow"}
    option_sets = _option_sets(app, sources)
    parsed = [(f, _tokens(f["formula"])) for f in app["formulas"]]
    properties = {}  # control path -> {property: tokens}
    for formula, tokens in parsed:
        properties.setdefault(formula["control"], {})[formula["property"]] = tokens
    parents = {path.rpartition("/")[0] for path in properties}
    controls = {path.rpartition("/")[2]: path for path in properties}
    variables = set().union(*(_defined_names(tokens, data) for _, tokens in parsed)) - {"ThisItem", "ThisRecord"}

    collections = {t for _, tokens in parsed for (_, f), _, (_, t) in zip(tokens, tokens[1:], tokens[2:])
                   if f in ("Collect", "ClearCollect")} - data.keys()
    not_tables = (variables | controls.keys() | {"ThisItem", "ThisRecord", "Parent", "Self"}) - data.keys()

    def shown_tokens(path: str) -> list:
        own = properties.get(path, {})
        return own.get("DataSource") or own.get("Items") or []

    def shown_by(path: str) -> set[str]:
        """Data sources that a gallery, form or combo box shows. All of them if it may show a variable."""
        tokens = shown_tokens(path)
        names = _bare_names(tokens)
        first = next((t for k, t in tokens if k == "name" and (t in data or t in not_tables)), None)
        choice = names & {"If", "Switch", "IfError", "Coalesce", "Table"} and names & not_tables
        if first in not_tables or names & collections or choice:
            return set(data)
        return names & data.keys()

    def stated(path: str) -> bool:
        """True if the control shows one data source by its plain name."""
        left = [token for token in shown_tokens(path) if token[1] not in ("[", "@", "]")]
        return len(left) == 1 and left[0][0] == "name" and left[0][1] in data

    def row_control(path: str) -> str:
        """The nearest gallery or form around the control, or ""."""
        if path not in parents:  # a combo box has Items too, but is not a row
            path = path.rpartition("/")[0]
        while path and not properties.get(path, {}).keys() & {"Items", "DataSource"}:
            path = path.rpartition("/")[0]
        return path

    for formula, tokens in parsed:
        file, path = formula["file"], formula["control"]
        where = f"{path}.{formula['property']}"
        used = _bare_names(tokens)
        in_formula = used & data.keys()
        defined = _defined_names(tokens, data)

        def column(source_names, text):
            for source_name in source_names:
                source = data[source_name]
                if text in source["columns"]:
                    add("possible", "app_column", name, source["target"], file, where, source["columns"][text])

        for source_name in sorted(in_formula):
            # Inside Filter(Orders, Customers = ...) the name may be a column, not the table.
            # Rows from a variable can be those of any table.
            others = data.keys() if (used & not_tables) - defined else in_formula
            shadowed = source_name in defined or any(
                source_name in data[other]["columns"] for other in others - {source_name})
            add("possible" if shadowed else "certain", f"app_{data[source_name]['kind']}", name,
                data[source_name]["target"], file, where)

        if formula["property"] == "DataField" and len(tokens) == 1 and tokens[0][0] == "string":
            form, field = row_control(path), tokens[0][1]
            if stated(form):  # the card states its column and the form states its data source
                source = data[next(iter(shown_by(form)))]
                add("certain", "app_column", name, source["target"], file, where,
                    _logical(field) if source["kind"] == "table" else field)
            else:
                column(shown_by(form), field)
            continue
        if formula["property"] in _COLUMN_LISTS:
            for kind, text in tokens:
                if kind == "string":
                    column(shown_by(path), text)

        rows = []  # for each token, the data sources whose row that expression may be
        calls = []  # function name of each open bracket
        for i, (kind, text) in enumerate(tokens):
            owner = set()
            after_dot = i > 0 and tokens[i - 1] == ("op", ".")
            following = tokens[i + 1:i + 2]
            if text == "(" and kind == "op":
                calls.append(tokens[i - 1][1] if i and tokens[i - 1][0] == "name" else "")
            elif kind == "op" and text in ")]":
                if text == ")" and calls:
                    calls.pop()
                owner = in_formula
            elif kind == "string" and calls and calls[-1] in _STRING_COLUMNS:
                column(in_formula, text)
            elif text == "SubmitForm" and following == [("op", "(")]:
                form = controls.get(tokens[i + 2][1] if i + 2 < len(tokens) else "")
                for source_name in sorted(shown_by(form) if form else data):
                    add("certain" if form and stated(form) else "possible", f"app_{data[source_name]['kind']}", name,
                        data[source_name]["target"], file, where)
            elif kind == "name" and following != [("op", "(")]:
                scope = in_formula
                if after_dot:
                    scope = rows[i - 2] if i > 1 else set()
                elif text in sources and following != [("op", ":")]:
                    if sources[text]["kind"] == "flow" and [t[1] for t in tokens[i + 1:i + 4]] == [".", "Run", "("]:
                        add("certain", "app_flow", name, sources[text]["target"], file, where)
                    rows.append({text} & data.keys())
                    continue
                elif text in option_sets:
                    for source_name, option_column in option_sets[text]:
                        add("possible", "app_column", name, sources[source_name]["target"], file, where, option_column)
                column(scope, text)

                targets = set().union(*(data[s]["lookups"].get(data[s]["columns"].get(text), ()) for s in scope))
                if targets:
                    owner = {n for n, s in data.items() if s["target"] in targets}
                elif after_dot:
                    if text in ("Selected", "LastSubmit") and tokens[i - 2][1] in controls:
                        owner = shown_by(controls[tokens[i - 2][1]])
                elif text == "ThisItem":
                    owner = shown_by(row_control(path))
                elif text == "ThisRecord":
                    owner = in_formula
                elif text in variables and text not in controls:
                    owner = data.keys()  # shortcut: any table; track what is assigned if this gets noisy
            rows.append(owner)


# --- Flows --------------------------------------------------------------------------------

def _table_index(solution: dict, apps: list) -> dict:
    """Everything known about tables: {"names", "sets", "columns", "navigation"}."""
    index = {"names": set(), "sets": {}, "columns": {}, "navigation": {}}
    for _, sources in apps:
        for source in sources.values():
            if source["kind"] == "table":
                index["names"].add(source["target"])
                index["sets"][source["set_name"]] = source["target"]
                index["columns"].setdefault(source["target"], set()).update(source["columns"].values())
                index["navigation"].setdefault(source["target"], {}).update(source["navigation"])
    for table in solution["tables"]:
        index["names"].add(table["name"])
        index["sets"][table["entity_set_name"].lower()] = table["name"]
        index["columns"].setdefault(table["name"], set()).update(c["name"] for c in table["columns"])
    index["sets"].pop("", None)
    return index


def _actions(definition: dict) -> dict:
    """Name -> trigger or action, from every nested scope, condition, loop and switch."""
    found, stack = {}, [_get(definition, "actions"), _get(definition, "triggers")]
    while stack:
        group = stack.pop()
        for name, action in (group.items() if isinstance(group, dict) else ()):
            if not isinstance(action, dict):
                continue
            found[name] = action
            cases = action.get("cases")
            stack += [_get(case, "actions") for case in (cases.values() if isinstance(cases, dict) else ())]
            stack += [action.get("actions"), _get(action, "else", "actions"), _get(action, "default", "actions")]
    return found


def _strings(action: dict):
    """Yield (path, text) for the action's own strings, without nested actions or sign-in data."""
    skip = {"actions", "else", "cases", "default", "runAfter", "metadata"}
    stack = [(k, v) for k, v in reversed(action.items()) if k not in skip]
    while stack:
        path, value = stack.pop()
        if isinstance(value, str):
            yield path, value
        elif path != "inputs/authentication" and isinstance(value, (dict, list)):
            items = value.items() if isinstance(value, dict) else enumerate(value)
            stack += [(f"{path}/{key}", child) for key, child in reversed(list(items))]


def _expressions(text: str):
    """Yield the expression parts of a flow string: all of "@...", or each "@{...}"."""
    if text.startswith("@") and not text.startswith(("@{", "@@")):
        yield text
        return
    for match in _EXPRESSION.finditer(text):
        yield match[1]


def _flow_links(flow: dict, solution: dict, tables: dict, add, warnings: list[str]) -> None:
    file = flow["file"]
    actions = _actions(flow["definition"])
    triggers = _get(flow["definition"], "triggers")
    trigger = next(iter(triggers), None) if isinstance(triggers, dict) else None
    variables = {v["name"]: v["value"] for v in solution["environment_variables"]}
    secrets = {v["name"] for v in solution["environment_variables"] if v.get("type") == "100000005"}

    def warn(action, text):
        warnings.append(f"{file}: {action}: {text}")

    def resolve(value):
        """The text a parameter holds, following environment variables. None if only known at run time."""
        if not isinstance(value, str):
            return None
        match = _PARAMETER.fullmatch(value)
        if match:
            parameter = _get(flow["definition"], "parameters", match.group(2).replace("''", "'"))
            schema = str(_get(parameter, "metadata", "schemaName"))
            if schema in secrets or str(_get(parameter, "type")).lower().startswith("secure"):
                return None  # a secret must never become a link target, which is printed
            value = variables.get(schema) or _get(parameter, "defaultValue")
            return value if isinstance(value, str) and value else None
        return None if value.startswith("@") or "@{" in value else value

    def table_name(action, value, by_set=True):
        value = value.lower()
        found = tables["sets"].get(value) if by_set else None
        if found or value in tables["names"]:
            return found or value
        warn(action, f"table {value!r} is not described in this export, shown as written")
        return value

    def column(table, name, where):
        name = _logical(name.partition("@")[0])
        if name:
            known = tables["columns"].get(table)
            add("certain" if not known or name in known else "possible", "flow_column", file, table, file, where, name)

    rows = {}  # action name -> (table, "row", "list" if the rows are in "value", or "array" if it is the rows)
    for name, action in actions.items():
        host, parameters = _get(action, "inputs", "host"), _get(action, "inputs", "parameters")
        api = (_get(host, "apiId")
               or _get(flow["connection_references"], _get(host, "connectionName"), "api", "name") or "")
        api = str(api).rsplit("/", 1)[-1]
        if not api and isinstance(host, dict) and host.keys() & {"connection", "connectionName"}:
            warn(name, "cannot tell which connector it uses, not linked")
            continue
        if not isinstance(parameters, dict):
            if api not in ("shared_commondataserviceforapps", "shared_sharepointonline"):
                continue
            parameters = {}
        base = f"{name} inputs/parameters/"
        if api == "shared_commondataserviceforapps":
            key = next((k for k in ("entityName", "subscriptionRequest/entityname") if k in parameters), None)
            operation = str(_get(host, "operationId")).removesuffix("WithOrganization")
            if key is None:
                if not operation.startswith("aibuilder"):  # an AI Builder prompt uses no table
                    warn(name, f"{operation} does not name its table in a known place, not linked")
                continue
            value = resolve(parameters[key])
            if value is None:
                warn(name, "the table is only known at run time, not linked")
                continue
            if parameters[key] != value and value.lower() not in tables["names"] | tables["sets"].keys():
                # A default value is free text, so it may be anything, even something private.
                warn(name, "the table comes from a parameter and is not described in this export, "
                           "so it is not linked and its name is not shown")
                continue
            table = table_name(name, value, key == "entityName")
            add("certain", "flow_table", file, table, file, base + key)
            if operation in _ROW_OPERATIONS:
                rows[name] = (table, "list" if operation == "ListRecords" else "row")
            _parameter_columns(name, parameters, table, tables, base, column, table_name, add, warn, file, resolve)
        elif api == "shared_sharepointonline":
            site, list_ = resolve(parameters.get("dataset")), resolve(parameters.get("table"))
            if site is None:
                warn(name, "the SharePoint site is only known at run time, not linked")
                continue
            if "table" in parameters and list_ is None:
                warn(name, "the SharePoint list is only known at run time, only the site is linked")
            elif list_:
                warn(name, "columns of a SharePoint list are not linked in flows")
            add("certain", "flow_sharepoint", file, _address(site) + (f"/{list_}" if list_ else ""), file,
                base + ("table" if list_ else "dataset"))
        elif "table" in parameters:
            warn(name, f"tables of connector {api!r} are not supported, not linked")

    def row_column(match, current):
        """(table, column or None, True if it is still a list) for a reference to a Dataverse row."""
        call, name = match["call"], (match["name"] or "").replace("''", "'")
        path, rest = ("/".join(a or b for a, b in _STEP.findall(match[part] or "")).split("/")
                      for part in ("path", "rest"))
        if call in ("items", "item"):
            source = loops.get(name if call == "items" else current)
            return (source, path[0], False) if source else None
        source = rows.get(trigger if call.startswith("trigger") else name)
        if source is None:
            return None
        if call in ("outputs", "triggerOutputs"):
            if path[0] != "body":
                return None
            path = path[1:] or [""]
        table, shape = source
        if shape != "row":
            if shape == "array":
                path = ["value"] + [step for step in path if step]
            if path[0] != "value":
                return None
            if match["pick"]:
                path = rest
            elif len(path) > 1 and path[1].strip().isdigit():
                path = path[2:] or [""]
            else:
                return table, None, True
        if path[0].lower() in _NOT_COLUMNS and path[0].lower() not in tables["columns"].get(table, ()):
            return None
        return table, path[0], False

    loops = {}  # loop, Select or Filter array action -> table of its current row
    sources = {name: source for name, action in actions.items()
               if isinstance(source := action.get("foreach") or _get(action, "inputs", "from"), str)}
    waiting = {}  # action -> the loops over its result
    for name, source in sources.items():
        for match in _ROW_REF.finditer(source):
            waiting.setdefault((match["name"] or "").replace("''", "'"), []).append(name)
    queue = list(sources)
    while queue:
        name = queue.pop()
        match = _ROW_REF.fullmatch(sources[name].strip("@{}"))
        found = row_column(match, name) if match and match["call"] else None
        if found and found[2] and name not in loops:
            loops[name] = found[0]
            if actions[name].get("type") == "Query":  # Filter array returns the same rows
                rows[name] = (found[0], "array")
                queue += waiting.get(name, ())
    for name, source in sources.items():
        if name not in loops and any(m["call"] and (m["name"] or trigger) in rows for m in _ROW_REF.finditer(source)):
            warn(name, "it goes through a computed list of rows, columns read from each row are not linked")

    for name, action in actions.items():
        for path, text in _strings(action):
            for expression in _expressions(text):
                for match in _ROW_REF.finditer(expression):
                    found = row_column(match, name) if match["call"] else None
                    if found and found[1]:
                        column(found[0], found[1], f"{name} {path}")
                    elif match["call"] == "item" and loops and name not in sources:
                        warn(name, "item() does not say which loop it belongs to, its columns are not linked")


def _parameter_columns(action, parameters, table, tables, base, column, table_name, add, warn, file,
                       resolve) -> None:
    """Columns that a Dataverse action names in its own parameters."""
    known = tables["columns"].get(table)
    item = parameters.get("item")
    if isinstance(item, dict):
        parameters = {**parameters, **{f"item/{field}": value for field, value in item.items()}}
    for key, value in parameters.items():
        where = base + key
        if value in (None, "", {}) or key in _NO_COLUMNS and not (key == "recordId" and "=" in str(value)):
            if not key.startswith("item/"):  # an empty value still sets its column
                continue
        if key.startswith("item") and "actionName" in parameters:
            continue  # inputs of a Dataverse action, not columns: actionName gives the warning
        if key.startswith("item/"):
            field = key.split("/")[1]
            name, _, bind = field.partition("@")
            if bind != "odata.bind":
                column(table, field, where)
                continue
            # A lookup is set through its navigation name, which is not always the column name.
            real = tables["navigation"].get(table, {}).get(name.lower())
            if real or name.lower() in tables["columns"].get(table, ()):
                column(table, real or name, where)
            else:
                warn(action, f"cannot tell which column {name!r} sets, not linked")
            target = re.match(r"(?:https?://[^@]*/|/)?(\w+)\(", value) if isinstance(value, str) else None
            if target:
                add("certain", "flow_table", file, table_name(action, target.group(1)), file, where)
            elif value:
                warn(action, f"cannot tell which table {name!r} points at, not linked")
        elif isinstance(item, dict) and key == "item":
            continue
        elif key == "fileImageFieldName":
            name = resolve(value)
            if name and (name == value or name.lower() in (known or ())):
                column(table, name, where)
            else:
                warn(action, f"{key} is only known at run time, not linked")
        elif key == "item" and "fileImageFieldName" in parameters:
            continue  # the content of the file
        elif (key in _COLUMN_TEXTS or key == "recordId") and isinstance(value, str):
            if value.startswith("@") and not value.startswith("@{"):
                if key != "recordId":
                    warn(action, f"{key} is built at run time, its columns are not linked")
                continue
            if not known:
                warn(action, f"columns of {table!r} are not described in this export, {key} is not linked")
                continue
            plain = _EXPRESSION.sub("\0", value)
            plain = re.sub(r"PropertyName\s*=\s*'(\w+)'", r" \1 ", plain)  # LastXDays(PropertyName='createdon')
            paths = "PropertyNames" in plain
            plain = _ODATA_VALUE.sub(" ", plain)
            # An expression after an operator or a comma is a value, unless commas separate column names.
            values = r"" if key == "$select" or key.endswith("attributes") else r"(?:\b(?:eq|ne|[gl][te])\s*|,\s*|=\s*)\0"
            if "\0" in (re.sub(values, " ", plain) if values else plain):
                warn(action, f"part of {key} is built at run time, any column named there is not linked")
            for word in re.findall(r"(?<![\w/.@-])[^\W\d]\w*(?![\w/.(:-])", plain):
                if word not in _ODATA_WORDS:
                    column(table, word, where)
            if paths or re.search(r"\w/\w", plain):
                warn(action, f"{key} goes through a lookup or a list of names, those columns are not linked")
        else:
            warn(action, f"parameter {key!r} is not supported, any column or table it names is not linked")


# --- Scripts ------------------------------------------------------------------------------

def _script_links(script: dict, tables: dict, add) -> None:
    """Known names in the text, comments included. All "possible": a script does not say which table a column is in."""
    file, text = script["file"], script["text"]
    found, line, position = {}, 1, 0  # lower-case name -> line numbers
    for match in _SCRIPT_NAMES.finditer(text):
        line += text.count("\n", position, match.start())
        position = match.start()
        for name in re.findall(r"\w+", match[0]):
            lines = found.setdefault(_logical(name), [])
            if lines[-1:] != [line] and len(lines) <= _MAX_LINES:
                lines.append(line if len(lines) < _MAX_LINES else "more")

    def link(kind, table, name, column=""):
        lines = found[name]
        add("possible", kind, file, table, file, f"line{'s' * (len(lines) > 1)} {', '.join(map(str, lines))}", column)

    for name in found:
        table = tables["sets"].get(name, name)
        if table in tables["names"]:
            link("script_table", table, name)
    for table, columns in tables["columns"].items():
        for name in sorted(found.keys() & columns, key=lambda n: (found[n][0], n)):
            link("script_column", table, name, name)

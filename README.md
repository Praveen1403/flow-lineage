# Flow Lineage

[![Tests](https://github.com/Praveen1403/flow-lineage/actions/workflows/test.yml/badge.svg)](https://github.com/Praveen1403/flow-lineage/actions/workflows/test.yml)

**See which Power Apps screens, Power Automate flows and form scripts use a Dataverse table or column, before you change it.**

Change or remove a column in Dataverse, and you often find out which apps and cloud flows used it only when they break. Flow Lineage reads an exported solution `.zip` and lists the screens, flow actions and scripts that use a table or column, without opening Power Apps.

It is open source and works offline on files: no Microsoft login, API or SDK.

## Example

The question: what uses the `Location` column of the `Incidents` table in the public `incident-reporting` sample?

```
$ uv run flowlineage impact samples/pnp/incident-reporting/incident-reporting.zip Incidents.Location
Impact of csa_csincident (Incident, Incidents) . csa_location (Location)

certain: 4
  app Incedent Reporting, screen ReportIncident
    frm_incident/Location_DataCard1.DataField  [Controls/9.json]
  flow Incident Assignment, action Send_an_email_(V2)_3  [Workflows/IncidentAssignment-6E5A9197-E359-EE11-BE6F-000D3A45ED19.json]
    inputs/parameters/emailMessage/Body
  flow Incident Assignment, action Send_an_email_(V2)_2  [Workflows/IncidentAssignment-6E5A9197-E359-EE11-BE6F-000D3A45ED19.json]
    inputs/parameters/emailMessage/Body
  flow Incident Assignment, action Send_an_email_(V2)  [Workflows/IncidentAssignment-6E5A9197-E359-EE11-BE6F-000D3A45ED19.json]
    inputs/parameters/emailMessage/Body

possible: 3
  app Incedent Reporting, screen ReportIncident
    frm_incident/Location_DataCard1.MaxLength  [Controls/9.json]
    frm_incident/Location_DataCard1.DisplayName  [Controls/9.json]
    frm_incident/Location_DataCard1.Default  [Controls/9.json]

The table itself is used in 17 places that may not name this column: impact csa_csincident

Not followed:
  apps: columns named on their own inside a formula over a collection or variable, columns of what a function
    returns for one, component properties, and column names in strings other than those README.md lists
  flows: columns reached through variables, Compose, Parse JSON or Select results, or a whole row passed on,
    column names built at run time, and calls that do not use the Dataverse or SharePoint connector
  scripts: names built at run time or passed in by a form, and names without "_" that are not in quotes or in
    $select, $filter, $orderby or $expand
```

One form field in the app and three emails in the flow use the column. `certain` means the export states the link. `possible` means a column name appears in an app formula or a script, but the export does not tie it to this table. (`Incedent` is spelled that way in the sample.)

## Requirements

- [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs Python 3.12 and the packages
- `make` and `curl`
- Docker with Compose, only for the optional graph view

| System | Status |
|---|---|
| macOS | Developed and tested here |
| Linux | The tests run on every push, except those that need the sample files |
| Windows | The tests run on every push, except those that need the sample files. The sample download and the `make` commands need a Unix shell, such as [WSL 2](https://learn.microsoft.com/windows/wsl/install) (not tested): clone the project into its own file system, not under `/mnt/c` |

## Quick start

Run every command from the project folder.

```sh
uv sync
```

### Sample files

The samples are not part of this repository. Download them from [pnp/powerplatform-samples](https://github.com/pnp/powerplatform-samples) (MIT) at commit `fce58178ed5a99e80c47e5cc9c98062e2fc9e963`. Some samples contain sensitive-looking values, so keep them on your machine. `samples/pnp/` is in `.gitignore`; leave it there.

```sh
base=https://raw.githubusercontent.com/pnp/powerplatform-samples/fce58178ed5a99e80c47e5cc9c98062e2fc9e963/samples
for file in contoso-school/ContosoSchool.zip incident-reporting/incident-reporting.zip \
    sharepoint-site-assistant/SharePointSiteAssistant.zip term-buddy/termbuddy.zip; do
  curl -sSfL --create-dirs -o "samples/pnp/$file" "$base/${file%/*}/solution/${file#*/}"
done
```

Check them. Each of the four lines must end in `OK`:

```sh
(cd samples/pnp && shasum -a 256 -c -) <<'SUMS'
177b105a182c12f2679d009625dc50d1248f6c756261293aec24339601c209f7  contoso-school/ContosoSchool.zip
0be70da11c220174cc6742c3bb1f7de8dd57a847def3e9e9f898e85236dbfd98  incident-reporting/incident-reporting.zip
e65d4e9033b9420bbaf2759e9b865424e6de3a29fdb32601735911fdc983000c  sharepoint-site-assistant/SharePointSiteAssistant.zip
7d2e29ec894acc53c60c0ed6a3fe8f5773afe0dc31e200790c08fdd755dff6e2  term-buddy/termbuddy.zip
SUMS
```

### Ask a question

```sh
uv run flowlineage impact samples/pnp/incident-reporting/incident-reporting.zip Incidents.Location
```

The answer is the output shown above. For your own solution, export it as a `.zip` and use its path. The other commands:

| Command | Shows |
|---|---|
| `uv run flowlineage inventory <solution.zip>` | apps, flows, scripts and tables |
| `uv run flowlineage links <solution.zip>` | every link and where it was found |
| `uv run flowlineage impact <solution.zip> <table>[.<column>]` | what uses a table or column |
| `uv run flowlineage impact <solution.zip> <table>.<column> --logical` | the same, matching logical names only: use it when a name is ambiguous |
| `uv run flowlineage export <solution.zip>` | OpenLineage events, written to `openlineage.jsonl` |
| `make test` | the tests (those that need samples are skipped without them) |

### See the graph in Marquez (optional)

[Marquez](https://github.com/MarquezProject/marquez) 0.50.0 draws the OpenLineage events. You also need Docker with Compose.

```sh
uv run flowlineage export samples/pnp/incident-reporting/incident-reporting.zip
make marquez
make load EVENTS=openlineage.jsonl
```

Lines starting with `warning:` say what the export could not tell, such as whether a table is read or written.

Open `http://127.0.0.1:3050`, pick the namespace `powerplatform.IncidentReporting` and open a job. The chain goes from the app, through the table `csa_csincident`, to the flow. The app does not call the flow: it writes the table, and the flow starts from that table. `make marquez-down` stops Marquez and deletes its data.

Known issues in Marquez 0.50.0:

- It answers 500 to an empty `inputFacets` on these events, so the exporter leaves that key out.
- Its jobs API shows empty inputs and outputs for these jobs. The lineage graph is right.
- The web page gives 404 on a reload of `/jobs`. Start again at `http://127.0.0.1:3050`.

The two Marquez images are built for amd64 only (`docker manifest inspect marquezproject/marquez:0.50.0`, and the same for `marquez-web`), so they run emulated on Apple Silicon.

## Accuracy

Measured with `make score` against hand-made labels for the four samples:

| Sample | certain: right of found | possible: right of found |
|---|---|---|
| contoso-school | 6 of 6 | 2 of 2 |
| incident-reporting | 54 of 54 | 38 of 38 |
| sharepoint-site-assistant | 30 of 30 | 15 of 16 |
| term-buddy | 25 of 25 | 18 of 22 |
| **total** | **115 of 115** | **73 of 78** |

No labelled link was missed, certain or possible.

How to read these numbers:

- **This is not an independent score.** The same author wrote the labels and the linker.
- **One sample had a separate review.** The reviewer, also an AI model, wrote its own link list for `incident-reporting` before seeing the labels. It judged all 90 reported links right and found 2 missing: the two buttons that submit a form. Both are now in the linker and the labels, so the score above includes them.
- **Host names are not checked.** The labels show SharePoint sites as `https://tenant.sharepoint.com`, and the score hides the real host the same way before it compares.
- **Four public samples are a small set.** They do not represent every company.
- **Read and write directions in the OpenLineage export are inferred** from action names and formulas. They were not checked against labels.
- **Flows that use SharePoint lists were only tested with made-up examples.**
- **Scripts were only tested with made-up examples.** None of the four samples has one.

## How it works

```
solution.zip -> reader -> apps, flows, scripts, tables -> linker -> links -+-> impact command
                                                                  +-> OpenLineage events -> Marquez
```

- `flowlineage/reader.py` reads the zip in memory, limits the unpacked size and the number of values it parses, and refuses XML with a DOCTYPE.
- `flowlineage/linker.py` finds links from apps, flows and scripts to tables, columns, SharePoint and flows.
- `flowlineage/impact.py` matches your table or column name and groups the links.
- `flowlineage/openlineage.py` writes one design-time event per app, flow and script. Only `certain` links are drawn. All links are listed in the job facet `flowlineage_links`.

## Limits

- Input is an exported solution with canvas apps, cloud flows, JavaScript web resources (form scripts) and Dataverse tables. Power BI, Copilot agents, desktop flows, model-driven apps, classic workflows, compiled plug-ins and scripts inside HTML web resources are not read.
- "No uses found" does not prove a column is safe to remove. These are not followed, and every `impact` answer says so:
  - In apps: columns named on their own inside a formula over a collection or variable, such as `Filter(colOrders, Total > 1)`; columns of what a function returns for one, such as `First(colOrders).Total`; component properties; and column names in strings, except in `DataField`, `DisplayFields`, `SearchFields` and functions such as `Search` and `SortByColumns`.
  - In flows: columns reached through variables, Compose, Parse JSON or Select results, or a whole row passed on; column names built at run time; and calls that do not use the Dataverse or SharePoint connector, such as plain HTTP requests.
  - In scripts: names built at run time or passed in by a form, and names without `_`, such as `name`, unless they are in quotes or in `$select`, `$filter`, `$orderby` or `$expand`.
- Every link from a script is `possible`. The script is searched as text, so a name in a comment counts, and a name that several tables have gives a link to each.
- A gallery, form or `varX.Column` over a variable or named formula can show rows of any table, so each table with a column of that name gets a `possible` link.
- `possible` links can be wrong, and are not drawn in the graph.
- The graph does not draw an app calling a flow. The link is still listed.
- The export format is not documented and can change. Unknown parts of the zip, unknown data source types, and unknown parameters of a Dataverse action give a warning. A new kind of formula or expression inside a known part can still be missed without one.
- The output shows names from your solution, including SharePoint site addresses and list names. User names, passwords and query strings are cut from those addresses. A plain-text parameter default or environment variable that holds a site or list is shown, because it is the answer; one that holds a table name is shown only if the export describes that table. Values marked secret are never used. Treat the output, and `openlineage.jsonl`, as private.
- One JSON file over 32 MB, or an export with more than 5 million values, is refused to protect your memory. The message names the limit to raise in `flowlineage/reader.py`.
- It never connects to a tenant, and never edits apps or flows.

## License and credits

MIT, see [LICENSE](LICENSE).

- Sample solutions and the names taken from them in `labels/` and the tests: [pnp/powerplatform-samples](https://github.com/pnp/powerplatform-samples), MIT, Copyright (c) 2021 Microsoft 365 Community.
- [openlineage-python](https://github.com/OpenLineage/OpenLineage) 1.56.0 and [Marquez](https://github.com/MarquezProject/marquez) 0.50.0, both Apache-2.0.

Not affiliated with Microsoft.

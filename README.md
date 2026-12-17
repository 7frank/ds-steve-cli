# Steve CLI

A CLI tool for the data platform. Commands are organized by concern: general workspace automation, data lakehouse operations, semantic knowledge graphs, and governance.

> **Upgrading from 0.x?** See [CHANGELOG.md](./CHANGELOG.md) — v1.0.0 introduces branch-isolated storage with breaking path changes that require a one-time data migration.

## Installation

```bash
# Add to your workspace
uv add steve-cli

# Or pin to a local editable copy (in your workspace pyproject.toml)
[tool.uv.sources]
steve-cli = { path = "../../packages/steve-cli", editable = true }
```

Upgrade to the latest version:

```bash
steve upgrade
```

---

## Platform

General-purpose commands for running jobs, managing local development processes, and working with the core infrastructure (object storage, secrets).

### `steve jobs` — run automation jobs

Runs tasks defined in `jobs.yaml`. Each job declares a command and optional env vars. Designed for data pipeline steps, seeding, bootstrapping, etc.

```bash
steve jobs              # interactive picker
steve jobs ls           # list all jobs with commands and env vars
steve jobs run <name>   # run a job by name
steve jobs run <name> -f path/to/jobs.yaml
```

`jobs.yaml` example:

```yaml
jobs:
  - name: seed-data
    command: ["uv", "run", "src/02_seed_data.py"]
    env:
      BATCH_SIZE: "500"
```

### `steve apps` — manage long-running apps

Starts, stops, and monitors local apps defined in `apps.yaml`. Apps are registered with the auth-proxy so they get a public URL inside the platform.

```bash
steve apps              # interactive picker
steve apps ls           # list apps with status and URLs
steve apps status       # show running/stopped status for all apps
steve apps start <name>
steve apps stop <name>
steve apps restart <name>
steve apps logs <name> [-n 100]
```

### `steve setup env` — decrypt secrets

Decrypts SOPS-encrypted `*.enc.env` files in the current directory and writes plaintext `.env` files.

```bash
steve setup env
```

### `steve buckets` — browse S3 storage

Interactive browser for S3/MinIO buckets. Detects available buckets from env vars (`BRONZE_ACCESS_KEY`, `SILVER_ACCESS_KEY`, `GOLD_ACCESS_KEY`, or `{WORKSPACE}_ACCESS_KEY`) and shows their contents as a file tree. Files can be opened in visidata.

```bash
steve buckets
```

---

## Workspaces

Commands for managing workspaces and cross-workspace data access. Available as `steve workspace` or the alias `steve ws`.

### `steve ws ls` — list workspaces

```bash
steve ws ls                   # list all active workspaces
steve ws ls --stage dev
```

### `steve ws create` — create a workspace

```bash
steve ws create <name>
steve ws create <name> --template <template-id>
steve ws create <name> --git-url <url> --branch <branch>
steve ws create <name> --skip-if-exists
steve ws create <name> --stage dev
```

### `steve ws link` — link consumer to producer

Links a consumer workspace to a producer workspace so the consumer can access the producer's gold tables. If you own the producer, the link is created immediately. If you own the consumer, a request is sent to the producer owner for approval.

```bash
steve ws link <consumer> <provider>
steve ws link mittelwerk-exec-cockpit mittelwerk-sales
steve ws link <consumer> <provider> --stage dev
steve ws link <consumer> <provider> --message "Needed for executive reporting"
```

### `steve ws clone` — clone a workspace repository

```bash
steve ws clone                     # interactive picker
steve ws clone <name>
steve ws clone <name> --dir ./my-workspace
steve ws clone <name> --dry-run
```

### `steve ws deactivate` / `reactivate` / `rm`

```bash
steve ws deactivate <name>
steve ws reactivate <name>
steve ws rm <name> [--force]
```

### `steve ws label` — manage workspace labels

```bash
steve ws label add <name> <label>
steve ws label rm <name> <label>
steve ws label ls <name>
```

---

## Data Lakehouse

Commands for working with the lakehouse layer: Iceberg tables accessed via Trino.

### `steve tables` — browse Iceberg tables via Trino

Interactive browser for Iceberg tables. Lists schemas and tables available via Trino, and opens them in visidata for inspection.

```bash
steve tables
```

Requires `TRINO_ENDPOINT` to be set. Install visidata for table preview:

```bash
uv pip install 'steve-cli[visidata]'
```

---

## Semantics & Knowledge Graphs

Commands for authoring and operating Virtual Knowledge Graphs (VKGs) — semantic layers that expose relational Iceberg data as RDF/SPARQL via Ontop.

There are two sides:
- **`ontology`** — the *author/publish* side: define concepts, register them in the Data Product Registry, compile VKG artifacts
- **`vkg`** — the *runtime/ops* side: manage named Ontop instances on the VKG control plane, run SPARQL queries

### `steve ontology` — author and publish ontologies

```bash
steve ontology ls                          # list registered packages in the registry
steve ontology ls --show-bindings          # include binding packages
steve ontology register <file.yaml>        # register a concept or binding YAML
steve ontology add <uri>                   # add a dependency URI to ontology.yaml
steve ontology build                       # resolve deps + compile → write vkg/ folder locally
steve ontology compile --root <uri> --binding <uri>   # compile and print artifact info
steve ontology push                        # compile + upload to VKG control plane (default slot)
steve ontology push --name <slot>          # push to a named VKG slot
steve ontology push -f ontology-consumer.yaml  # use a different manifest file
steve ontology push --frozen               # fail if lock file is absent or stale (like npm ci)
```

Manifest format (`ontology.yaml`):

```yaml
# Option A: workspace that owns ontology files
packages:
  - path: ontologies/order_core.yaml
bindings:
  - path: ontologies/binding_order_iceberg.yaml
compile:
  root: dp://o/acme/concepts/order/core
  binding: dp://o/acme/bindings/order/iceberg

# Option B: consumer workspace (resolves deps from registry, no local files)
dependencies:
  - dp://o/acme/concepts/party/core
  - dp://o/acme/concepts/order/core
compile:
  root: dp://o/acme/concepts/order/core
  binding: dp://o/acme/bindings/order/iceberg
```

After `push`, a lock file (`ontology.lock.yaml`) is written with resolved package versions and Iceberg snapshot IDs for audit and future time-travel SQL rewriting.

### `steve vkg` — operate VKG instances

```bash
steve vkg ls                              # list all slots: status, concept counts, SPARQL URL
steve vkg status <name>                   # detailed status for one slot
steve vkg start <name>                    # start a stopped slot
steve vkg stop <name>                     # stop a running slot (persists desired=stopped)
steve vkg sparql <name> "<SPARQL query>"  # run a SPARQL query and print results as a table
steve vkg sparql <name> "<query>" --format json
steve vkg logs <name> [-n 50]            # tail the Ontop process log for a slot
```

Desired state is persisted per slot — slots with `desired=running` are automatically restored after a pod restart.

---

## Governance

Commands for managing access policies on the Policy Control Plane (PCP). Available as `steve policies` or the alias `steve p`.

### `steve policies apply` — apply access policies

Applies role-based access policies from a YAML file to the Policy Control Plane.

```bash
steve policies apply                      # apply from ./policies/access.yaml
steve policies apply -f custom/path.yaml
steve policies apply --validate warn      # warn about unknown tables/schemas
steve policies apply --validate error     # fail on unknown tables/schemas
```

### `steve policies ls` — list registered PDPs

Lists all registered Policy Decision Points and their attached workspaces and policy names.

```bash
steve policies ls
```

### `steve policies show` — show policy content

Shows the full Rego/JSON policy content for a PDP. Interactive picker if no name is given.

```bash
steve policies show
steve policies show <pdp-name>
```

### `steve policies diff` — diff local vs live policies

Shows the diff between local policy files and the live PCP state.

```bash
steve policies diff
steve policies diff -f custom/path.yaml
```

### `steve policies consumer` — set consumer table policies

Sets the row/column access policies that control which gold tables a consumer workspace can query. Sends the same payload as the ConsumerTrinoPolicy UI. Use an empty array to clear all policies.

```bash
steve policies consumer \
  --producer <producer-workspace> \
  --consumer <consumer-workspace> \
  --json '<policy-array>'

# Example: grant access to three gold tables
steve policies consumer \
  --producer mittelwerk-sales \
  --consumer mittelwerk-exec-cockpit \
  --stage dev \
  --json '[
    {"tableName":"gold_revenue","branch":"main"},
    {"tableName":"gold_profitability","branch":"main"},
    {"tableName":"gold_sales_pipeline","branch":"main"}
  ]'

# Clear all policies for a consumer
steve policies consumer \
  --producer mittelwerk-sales \
  --consumer mittelwerk-exec-cockpit \
  --json '[]'
```

The `--json` array accepts `TrinoTablePolicy` objects:

| Field | Required | Description |
|---|---|---|
| `tableName` | yes | Gold table name (without schema prefix) |
| `branch` | yes | Branch / Iceberg snapshot label (e.g. `main`) |
| `allowedColumns` | no | Column allowlist; omit to allow all columns |
| `rowFilter` | no | OPA Rego expression for row-level filtering |

The producer workspace must already be linked as a data source for the consumer (`steve ws link`).

---

## Superset Charts & Dashboards

Commands for managing Superset datasets, charts, and dashboards as code.
Charts and dashboards are defined in YAML files using a `kind:` discriminator
(similar to Kubernetes manifests). Multiple documents can live in one file or
across many files.

### `steve push` — push charts and dashboards in one command

The primary command. Reads all YAML files matching the glob, processes
`kind: Chart` documents first (ensuring datasets exist, then creating/updating
charts), then `kind: Dashboard` documents.

```bash
steve push                   # charts/*.yaml (default)
steve push 'charts/*.yaml'
```

Output:

```
Found 5 Chart doc(s)
  ensuring dataset: main.gold_revenue (workspace=mittelwerk-sales, tier=gold)
  ...
  ✓ created: gold_revenue
  ...
  Found 1 Dashboard doc(s), chart registry: 5 charts
  Pushing dashboard: Executive Cockpit
    resolved: gold_revenue → id=74
  ✓ pushed: Executive Cockpit
✓ Push complete.
```

### `steve charts create` — scaffold charts.yaml from table names

Generates a `kind: Chart` YAML entry for each table without touching Superset.
If a Superset dataset already exists for the table, its columns are populated automatically;
otherwise a stub is written (edit the `columns:` list before pushing).

Table names are passed as arguments or piped from stdin:

```bash
# Explicit table names
steve charts create gold_revenue gold_customers --tier gold --workspace mittelwerk-sales

# Pipe from steve tables ls — replaces the old xargs pattern
uv run steve tables ls --tier gold | uv run steve charts create --tier gold --workspace mittelwerk-sales
```

If `charts/charts.yaml` already exists, new tables are appended and existing entries are
left untouched. Run `steve charts push` afterwards to create/update everything in Superset.

### `steve charts pull` — export charts from Superset

Exports existing Superset charts as `kind: Chart` YAML. The `workspace` and
`tier` fields are extracted from the database connection name so the YAML is
portable across installations.

```bash
steve charts pull                     # all charts → charts/charts.yaml
steve charts pull --name '*gold*'     # filter by name pattern
steve charts pull --chart-id 7        # specific chart by ID
steve charts pull -o charts/          # output directory (default: charts/)
```

### `steve charts push` — push charts and dashboards

Detects `kind:` in each document and handles both types: `kind: Chart` docs
first (ensures datasets, creates/updates charts), then `kind: Dashboard` docs.
Also accepts a `.zip` Superset chart bundle.

```bash
steve charts push                     # charts/*.yaml (default)
steve charts push 'charts/*.yaml'
steve charts push bundle.zip          # native Superset chart bundle
```

### YAML format

**`kind: Chart`** — defines a single Superset table chart. The `dataset` block
uses `workspace` + `tier` instead of a database UUID so the file is reusable
across installations.

```yaml
---
kind: Chart
name: gold_revenue
type: table
dataset:
  workspace: mittelwerk-sales   # producer workspace name
  tier: gold                    # gold / silver / bronze
  schema: main
  table: gold_revenue
columns:
  - invoice_id
  - invoice_date
  - revenue
  - gross_profit
```

**`kind: Dashboard`** — references charts by name. Charts must exist as
`kind: Chart` documents in the same YAML glob.

```yaml
---
kind: Dashboard
spec_version: "1"
dashboard:
  title: Executive Cockpit
  slug: exec-cockpit
charts:
  - gold_revenue
  - gold_sales_pipeline
  - gold_customers
layout:
  rows:
    - [gold_revenue, gold_sales_pipeline]
    - [gold_customers]
```

Chart entries can include an optional `pattern` for glob fallback:

```yaml
charts:
  - name: gold_revenue
    pattern: '*revenue*'   # fallback if exact name not found
```

### Typical workflow

**Version-controlled charts** (known table list, committed YAML):

```bash
# 1. Scaffold charts.yaml from table names (fetches columns if datasets exist)
uv run steve tables ls --tier gold | uv run steve charts create --tier gold --workspace my-producer

# 2. Edit charts/charts.yaml, add a kind: Dashboard doc

# 3. Push everything (ensures datasets, creates/updates charts and dashboard)
steve charts push 'charts/*.yaml'
```

Wire into `jobs.yaml` for scheduled sync:

```yaml
jobs:
  - name: sync-charts-and-dashboard
    description: "Ensure datasets, create/update charts and dashboard from YAML"
    cron: "0 3 * * *"
    command: [uv, run, steve, charts, push, "charts/*.yaml"]
```

**Dynamic charts** (tables appear at runtime from `steve import`, no committed YAML):

```bash
# After import, discover tables and sync charts via a temp dir — no working-tree files
D=$(mktemp -d) && uv run steve tables ls --tier bronze | uv run steve charts create --tier bronze -o "$D" && uv run steve charts push "$D/*.yaml"
```

---

## Environment variables

| Variable | Used by | Description |
|---|---|---|
| `REGISTRY_URL` | `ontology` | Data Product Registry URL (default: `http://localhost:8765`) |
| `REGISTRY_TOKEN` | `ontology` | Pre-issued JWT for the registry |
| `REGISTRY_JWT_SECRET` | `ontology` | Secret to mint a JWT (if no token) |
| `REGISTRY_ORG` | `ontology` | Org claim for minted JWT |
| `VKG_CONTROL_PLANE_URL` | `ontology push`, `vkg` | Control plane URL (default: `http://localhost:18081`) |
| `TRINO_ENDPOINT` | `ontology push`, `tables` | Trino HTTP URL for snapshot capture and table browsing |
| `STEVE_STAGE` | all platform commands | Default stage (`dev`, `prod`); overridden by `--stage` |

---

## File Metadata Extraction

Steve automatically extracts metadata from files read or written via `MetadataRegistry`. The extractor is chosen by file extension.

| Extension | Extractor | Requires |
|---|---|---|
| `.parquet`, `.pq` | `ParquetExtractor` | `pip install steve-cli[polars]` |
| `.csv`, `.tsv`, `.txt` | `CsvExtractor` | stdlib only |
| `.json`, `.jsonl`, `.ndjson` | `JsonExtractor` | stdlib only |
| `.xlsx`, `.xls`, `.xlsm` | `ExcelExtractor` | `pip install steve-cli[excel]` |
| anything else | `GenericExtractor` | stdlib only |

Custom extractors can be registered at startup:

```python
from steve_cli.storage.metadata.port import MetadataExtractorPort, FileMetadata, ColumnMetadata
from steve_cli.storage.metadata.registry import MetadataRegistry

class AvroExtractor(MetadataExtractorPort):
    extensions = (".avro",)

    def extract(self, data: bytes, path: str) -> FileMetadata:
        import fastavro, io
        reader = fastavro.reader(io.BytesIO(data))
        schema = reader.writer_schema
        columns = [ColumnMetadata(name=f["name"], type=str(f["type"])) for f in schema.get("fields", [])]
        return FileMetadata(format="avro", size_bytes=len(data), rows=len(list(reader)), columns=columns)

MetadataRegistry.register("avro", AvroExtractor)
```

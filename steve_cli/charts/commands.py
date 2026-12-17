from __future__ import annotations

import json
from pathlib import Path

import click
from dotenv import load_dotenv

from . import charts_group


def _load_env() -> None:
    cwd = Path.cwd()
    for ef in [".env", ".workspaces.env"]:
        load_dotenv(cwd / ef)


def _auto_detect_gold_producer(datameshx_url: str, dmx_token: str, ws_id: str) -> str | None:
    """Return the single producer workspace ID for ws_id, or None if no producers exist."""
    import urllib.request as _urlreq
    req = _urlreq.Request(
        f"{datameshx_url}/api/v1/workspaces/{ws_id}/with-producers",
        headers={"Authorization": f"Bearer {dmx_token}"},
    )
    with _urlreq.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode())
    producers = [w for w in data.get("workspaces", []) if w["id"] != ws_id]
    if len(producers) == 1:
        return producers[0]["id"]
    if len(producers) > 1:
        names = ", ".join(p.get("name", p["id"]) for p in producers)
        raise click.ClickException(
            f"Multiple producer workspaces found ({names}). Use --producer to specify one."
        )
    return None



@charts_group.command("list")
@click.option("--tier", default="bronze", type=click.Choice(["bronze", "silver", "gold"]), show_default=True)
def charts_list(tier: str):
    """List Superset datasets registered for this workspace tier."""
    _load_env()
    from steve_cli.superset.client import _make_superset_client

    ss = _make_superset_client()
    datasets = ss.list_datasets(tier)
    if not datasets:
        click.echo("No datasets found.")
        return
    for ds in datasets:
        click.echo(f"  {ds.get('schema', '')}.{ds.get('table_name', '')}  (id={ds.get('id')})")


def _chart_slug(name: str) -> str:
    """Convert a chart name to a filename slug: 'Revenue YTD' → 'revenue_ytd'."""
    import re
    slug = name.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "_", slug)
    return slug.strip("_")


def _write_chart_docs(
    docs: list[dict],
    output_dir: str,
    single_file: str | None,
) -> list[Path]:
    """Write chart docs to individual files or a single file.

    Returns the list of files written.
    """
    import yaml as yaml_lib
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if single_file:
        dest = Path(single_file)
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Merge with any existing docs in that file
        existing: list[dict] = []
        if dest.exists():
            existing = [d for d in yaml_lib.safe_load_all(dest.read_text()) if isinstance(d, dict)]
        existing_names = {d.get("name") for d in existing}
        new = [d for d in docs if d.get("name") not in existing_names]
        all_docs = existing + new
        dest.write_text(yaml_lib.dump_all(all_docs, sort_keys=False, default_flow_style=False,
                                          allow_unicode=True, explicit_start=True))
        return [dest]

    written: list[Path] = []
    for doc in docs:
        name = doc.get("name", "chart")
        dest = out / f"{_chart_slug(name)}.yaml"
        dest.write_text(yaml_lib.dump(doc, sort_keys=False, default_flow_style=False,
                                      allow_unicode=True, explicit_start=True))
        written.append(dest)
    return written


@charts_group.command("create")
@click.argument("tables", nargs=-1, required=False)
@click.option("--tier", default="gold", type=click.Choice(["bronze", "silver", "gold"]), show_default=True)
@click.option("--workspace", "workspace_name", default=None,
              help="Producer workspace name (required for cross-workspace gold datasets)")
@click.option("--schema", "schema_name", default=None,
              help="Trino schema (default: 'main' for gold)")
@click.option("-o", "--output", "output_dir", default="charts", show_default=True,
              help="Output directory for per-chart files (default)")
@click.option("-f", "--file", "single_file", default=None,
              help="Write all charts into a single YAML file instead of per-chart files")
def charts_create(tables: tuple, tier: str, workspace_name: str | None, schema_name: str | None,
                  output_dir: str, single_file: str | None):
    """Scaffold kind: Chart YAML for one or more tables.

    By default writes one file per chart (charts/{name}.yaml).
    Use -f to funnel everything into a single file.

    TABLE names can be passed as arguments or piped via stdin (one per line).
    Looks up columns from an existing Superset dataset; writes a stub if none found.
    Does not create anything in Superset — run 'steve charts push' afterwards.

    \b
    Examples:
      steve charts create gold_revenue gold_customers --tier gold --workspace mittelwerk-sales
      uv run steve tables ls --tier gold | uv run steve charts create --tier gold --workspace mittelwerk-sales
      steve charts create gold_revenue --tier gold -f charts/charts.yaml  # single file
    """
    import sys
    import yaml as yaml_lib
    _load_env()
    from steve_cli.superset.client import _make_superset_client

    # Collect table names from args or stdin
    table_names: list[str] = list(tables)
    if not table_names and not sys.stdin.isatty():
        table_names = [line.strip() for line in sys.stdin if line.strip()]

    if not table_names:
        raise click.UsageError("Provide table names as arguments or pipe them via stdin.")

    if tier == "gold" and not workspace_name:
        click.secho("  ⚠ --workspace not set for gold tier; dataset ref will be incomplete", fg="yellow")

    schema = schema_name or ("main" if tier == "gold" else None)
    if not schema:
        try:
            from steve_cli.storage.branch import get_branch_prefix
            schema = get_branch_prefix()
        except Exception:
            schema = "main"

    ss = _make_superset_client()

    # Collect names already on disk to skip duplicates
    out = Path(output_dir)
    existing_names: set[str] = set()
    if single_file and Path(single_file).exists():
        existing_names = {d.get("name") for d in yaml_lib.safe_load_all(Path(single_file).read_text())
                          if isinstance(d, dict) and d.get("kind") == "Chart"}
    elif not single_file and out.exists():
        for f in out.glob("*.yaml"):
            for d in yaml_lib.safe_load_all(f.read_text()):
                if isinstance(d, dict) and d.get("kind") == "Chart":
                    existing_names.add(d.get("name"))

    new_docs: list[dict] = []
    for table in table_names:
        if table in existing_names:
            click.echo(f"  {table} — already exists, skipping")
            continue

        columns: list[str] = []
        try:
            matches = ss.find_datasets_by_name(table)
            if schema:
                matches = [d for d in matches if d.get("schema") == schema]
            if matches:
                full = ss.get_dataset(matches[0]["id"])
                columns = [c["column_name"] for c in full.get("columns", [])
                           if c.get("column_name") and not c.get("column_name", "").startswith("__")]
        except Exception:
            pass

        dataset_ref: dict = {"schema": schema, "table": table}
        if workspace_name:
            dataset_ref = {"workspace": workspace_name, "tier": tier, **dataset_ref}

        doc: dict = {"kind": "Chart", "name": table, "type": "table", "dataset": dataset_ref}
        if columns:
            doc["columns"] = columns

        new_docs.append(doc)
        status = f"({len(columns)} columns)" if columns else "(dataset not found — columns omitted)"
        click.echo(f"  {table} {status}")

    if not new_docs:
        click.secho("Nothing new to add.", fg="yellow")
        return

    written = _write_chart_docs(new_docs, output_dir, single_file)
    dest_str = str(single_file) if single_file else f"{output_dir}/<name>.yaml"
    click.secho(f"\n✓ {len(new_docs)} Chart doc(s) → {dest_str}", fg="green")


@charts_group.command("pull")
@click.option("--chart-id", "chart_ids", type=int, multiple=True, help="Chart ID to export (repeatable)")
@click.option("--name", "name_pattern", default=None, help="fnmatch pattern on chart name, e.g. '*revenue*'")
@click.option("-o", "--output", "output_dir", default="charts", show_default=True,
              help="Output directory for per-chart/dashboard files (default)")
@click.option("-f", "--file", "single_file", default=None,
              help="Write everything into a single YAML file instead of per-item files")
def charts_pull(chart_ids: tuple, name_pattern: str | None, output_dir: str, single_file: str | None):
    """Export charts and dashboards from Superset as kind: Chart / kind: Dashboard YAML.

    By default writes one file per item (charts/{name}.yaml).
    Use -f to funnel everything into a single file.

    \b
    Examples:
      steve charts pull                           # all charts + dashboards, one file each
      steve charts pull --chart-id 7
      steve charts pull --name '*gold*'
      steve charts pull -f charts/charts.yaml     # single file
    """
    _load_env()
    from steve_cli.superset.client import _make_superset_client
    import yaml as yaml_lib

    ss = _make_superset_client()

    # --- pull charts ---
    if chart_ids:
        ids = list(chart_ids)
    elif name_pattern:
        matched = ss.list_charts(name_pattern)
        if not matched:
            click.secho(f"No charts match pattern '{name_pattern}'.", fg="yellow")
            ids = []
        else:
            ids = [c["id"] for c in matched]
            click.echo(f"Found {len(ids)} chart(s) matching '{name_pattern}'")
    else:
        all_charts = ss.list_charts()
        ids = [c["id"] for c in all_charts]
        if ids:
            click.echo(f"Exporting {len(ids)} chart(s)")

    chart_docs: list[dict] = []
    if ids:
        import io as _io
        import zipfile as _zipfile
        import yaml as _yaml
        from chartwright.decompile import _chart_to_spec
        from steve_cli.superset.chartwright_bridge import portable_dataset_lookup
        lookup = portable_dataset_lookup(ss)
        for cid in ids:
            zip_bytes = ss.export_chart(cid)
            zf = _zipfile.ZipFile(_io.BytesIO(zip_bytes))
            cy_name = next((n for n in zf.namelist() if "/charts/" in n and n.endswith(".yaml")), None)
            if not cy_name:
                click.secho(f"  ⚠ chart id={cid}: no chart YAML in export ZIP", fg="yellow")
                continue
            cy = _yaml.safe_load(zf.read(cy_name))
            losses: list = []
            spec = _chart_to_spec(cy, lookup, losses)
            for loss in losses:
                click.secho(f"  ⚠ {loss.where}: {loss.what}", fg="yellow")
            if spec:
                chart_docs.append({"kind": "Chart", **spec})

    # --- pull dashboards (unless filtering by chart id/name) ---
    dashboard_docs: list[dict] = []
    if not chart_ids and not name_pattern:
        all_dashboards = ss.list_dashboards()
        if all_dashboards:
            click.echo(f"Exporting {len(all_dashboards)} dashboard(s)")
            from chartwright.decompile import decompile_bundle
            from steve_cli.superset.chartwright_bridge import portable_dataset_lookup
            lookup = portable_dataset_lookup(ss)
            for d in all_dashboards:
                click.echo(f"  Decompiling dashboard id={d['id']} ({d.get('title', '')})")
                zip_bytes = ss.export_dashboard(d["id"])
                result = decompile_bundle(zip_bytes, lookup)
                for loss in result.losses:
                    click.secho(f"    ⚠ {loss.where}: {loss.what}", fg="yellow")
                spec_dict = result.spec
                raw_charts = spec_dict.get("charts", [])
                chart_names = [c["name"] if isinstance(c, dict) else c for c in raw_charts]
                dashboard_meta = spec_dict.get("dashboard", {})
                ordered = {
                    "kind": "Dashboard",
                    "spec_version": spec_dict.get("spec_version", "1"),
                    "dashboard": {k: v for k, v in dashboard_meta.items() if k in ("title", "slug")},
                    "charts": chart_names,
                    "layout": spec_dict.get("layout", {}),
                }
                if spec_dict.get("filters"):
                    ordered["filters"] = spec_dict["filters"]
                dashboard_docs.append(ordered)

    # --- write output ---
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if single_file:
        dest = Path(single_file)
        dest.parent.mkdir(parents=True, exist_ok=True)
        all_docs = chart_docs + dashboard_docs
        dest.write_text(yaml_lib.dump_all(all_docs, sort_keys=False, default_flow_style=False,
                                          allow_unicode=True, explicit_start=True))
        click.secho(f"\n✓ Exported {len(chart_docs)} chart(s) + {len(dashboard_docs)} dashboard(s) → {dest}",
                    fg="green")
        return

    written: list[Path] = []
    for doc in chart_docs:
        name = doc.get("name", "chart")
        dest = out / f"{_chart_slug(name)}.yaml"
        dest.write_text(yaml_lib.dump(doc, sort_keys=False, default_flow_style=False,
                                      allow_unicode=True, explicit_start=True))
        written.append(dest)
    for doc in dashboard_docs:
        title = doc.get("dashboard", {}).get("title") or doc.get("title", "dashboard")
        dest = out / f"{_chart_slug(title)}.yaml"
        dest.write_text(yaml_lib.dump(doc, sort_keys=False, default_flow_style=False,
                                      allow_unicode=True, explicit_start=True))
        written.append(dest)
        click.echo(f"  dashboard → {dest.name}")

    click.secho(
        f"\n✓ Exported {len(chart_docs)} chart(s) + {len(dashboard_docs)} dashboard(s) → {output_dir}/",
        fg="green",
    )


def _do_charts_push(all_chart_docs: list[dict], validate: bool = False) -> dict[str, int]:
    """Core chart push logic — called by both `charts push` and `steve push`.

    Returns a mapping of chart_name → Superset chart ID.
    """
    import yaml as yaml_lib
    from chartwright.compiler import _chart_params
    from chartwright.spec import load_spec
    from steve_cli.superset.chartwright_bridge import _normalize_dataset_ref, build_resolution
    from steve_cli.superset.client import _make_superset_client

    ss = _make_superset_client()

    click.echo(f"Found {len(all_chart_docs)} Chart doc(s)")

    # Ensure datasets exist before resolving — creates them if absent.
    try:
        from steve_cli.cli import _resolve_stage, _resolve_workspace_id
        _, datameshx_url, dmx_token = _resolve_stage(None)
        ws_id_cache: dict[str, str] = {}
        seen_datasets: set[tuple] = set()
        for d in all_chart_docs:
            ds_ref = d.get("dataset", {})
            ws_name = ds_ref.get("workspace")
            tier    = ds_ref.get("tier")
            schema  = ds_ref.get("schema")
            table   = ds_ref.get("table")
            if not (ws_name and tier and schema and table):
                continue
            key = (ws_name, tier, schema, table)
            if key in seen_datasets:
                continue
            seen_datasets.add(key)
            if ws_name not in ws_id_cache:
                ws_id_cache[ws_name] = _resolve_workspace_id(datameshx_url, dmx_token, ws_name)
            producer_ws_id = ws_id_cache[ws_name]
            click.echo(f"  ensuring dataset: {schema}.{table} (workspace={ws_name}, tier={tier})")
            ss.ensure_dataset(tier, schema, table, producer_ws_id=producer_ws_id)
    except click.ClickException:
        raise
    except Exception as exc:
        click.secho(f"  ⚠ dataset ensure skipped: {exc}", fg="yellow")

    # Strip 'kind', normalize workspace/tier → database placeholder for chartwright
    chart_specs = []
    for d in all_chart_docs:
        spec = {k: v for k, v in d.items() if k != "kind"}
        if "dataset" in spec:
            spec["dataset"] = _normalize_dataset_ref(spec["dataset"])
        chart_specs.append(spec)

    stub_spec_dict = {
        "spec_version": "1",
        "dashboard": {"title": "Charts", "slug": "charts"},
        "charts": chart_specs,
        "layout": {"rows": [[c["name"]] for c in chart_specs]},
    }
    spec = load_spec(stub_spec_dict)
    resolution = build_resolution(spec, ss)

    if not resolution.ok:
        for err in resolution.errors:
            click.secho(f"  ✗ {err.ref}: {err.detail}", fg="red")
        raise SystemExit(1)

    chart_ids: dict[str, int] = {}
    for chart in spec.charts:
        params = _chart_params(chart, spec, resolution)
        ds = resolution.for_chart(chart.dataset)
        existing = [c for c in ss.list_charts(chart.name) if c["slice_name"] == chart.name]

        if existing:
            ss.update_chart(existing[0]["id"], {
                "params": json.dumps(params),
                "datasource_id": ds.id,
                "datasource_type": "table",
            })
            chart_ids[chart.name] = existing[0]["id"]
            click.echo(f"  ✓ updated: {chart.name}")
        else:
            r = ss._post("/api/v1/chart/", json={
                "datasource_id": ds.id,
                "datasource_type": "table",
                "viz_type": params.get("viz_type", "table"),
                "slice_name": chart.name,
                "params": json.dumps(params),
            })
            r.raise_for_status()
            chart_ids[chart.name] = r.json().get("id")
            click.echo(f"  ✓ created: {chart.name}")

    if validate:
        errors: list[str] = []
        for name, cid in chart_ids.items():
            if cid is None:
                continue
            err = ss.validate_chart(cid)
            if err:
                click.secho(f"  ✗ {name}: {err}", fg="red")
                errors.append(name)
            else:
                click.secho(f"  ✓ {name}: data OK", fg="green")
        if errors:
            raise SystemExit(1)

    return chart_ids


@charts_group.command("push")
@click.argument("pattern", default="charts/*.yaml")
@click.option("--validate", is_flag=True, default=False,
              help="After pushing, run a data query on each chart and report errors.")
def charts_push(pattern: str, validate: bool):
    """Create/update Superset charts and dashboards from YAML (kind: Chart / kind: Dashboard).

    Processes both kinds found in PATTERN: charts first (ensures datasets, creates/updates
    charts), then dashboards. PATTERN can also be a .zip Superset chart bundle.

    \b
    Examples:
      steve charts push                  # charts/*.yaml (default)
      steve charts push 'charts/*.yaml'
      steve charts push bundle.zip       # native Superset chart bundle
    """
    _load_env()
    cwd = Path.cwd()
    p = Path(pattern)

    if p.suffix == ".zip" and p.exists():
        from steve_cli.superset.client import _make_superset_client
        ss = _make_superset_client()
        click.echo(f"Importing {p} ...")
        ss.import_charts(p.read_bytes(), overwrite=True)
        click.secho("✓ Import complete.", fg="green")
        return

    import glob as _glob
    import yaml as yaml_lib
    # Support absolute patterns (e.g. /tmp/pull-test/*.yaml) and relative ones
    if Path(pattern).is_absolute() or pattern.startswith("/"):
        files = sorted(Path(f) for f in _glob.glob(pattern))
    else:
        files = sorted(cwd.glob(pattern))
    if not files:
        click.secho(f"No files matched '{pattern}'", fg="yellow")
        return

    all_docs: list[dict] = []
    for f in files:
        all_docs.extend(d for d in yaml_lib.safe_load_all(f.read_text()) if isinstance(d, dict))

    chart_docs = [d for d in all_docs if d.get("kind") == "Chart"]
    dashboard_docs = [d for d in all_docs if d.get("kind") == "Dashboard"]

    if not chart_docs and not dashboard_docs:
        click.secho("No kind: Chart or kind: Dashboard documents found.", fg="yellow")
        return

    if chart_docs:
        _do_charts_push(chart_docs, validate=validate)

    if dashboard_docs:
        from steve_cli.dashboards.commands import _do_dashboards_push
        _do_dashboards_push(dashboard_docs, all_docs)

    click.secho("✓ Push complete.", fg="green")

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


@charts_group.command("sync")
@click.argument("table_name")
@click.option("--tier", default="bronze", type=click.Choice(["bronze", "silver", "gold"]), show_default=True)
@click.option("--schema", "schema_override", default=None, help="Trino schema (default: current git branch)")
@click.option("--producer", "producer_ws_name", default=None,
              help="Producer workspace name; use its gold database instead of this workspace's own. "
                   "Auto-detected for gold tier when this workspace is a consumer.")
def charts_sync(table_name: str, tier: str, schema_override: str | None, producer_ws_name: str | None):
    """Ensure a Superset dataset + table chart exist for TABLE_NAME.

    Creates the dataset if absent, then creates a table chart if none exists.
    Safe to re-run — both steps are idempotent.
    """
    _load_env()
    from steve_cli.storage.branch import get_branch_prefix
    from steve_cli.superset.client import _make_superset_client

    schema = schema_override or get_branch_prefix()
    ss = _make_superset_client()

    producer_ws_id = None
    if producer_ws_name:
        from steve_cli.cli import _resolve_stage, _resolve_workspace_id
        _, datameshx_url, dmx_token = _resolve_stage(None)
        producer_ws_id = _resolve_workspace_id(datameshx_url, dmx_token, producer_ws_name)
    elif tier == "gold":
        try:
            from steve_cli.cli import _resolve_stage
            _, datameshx_url, dmx_token = _resolve_stage(None)
            producer_ws_id = _auto_detect_gold_producer(datameshx_url, dmx_token, ss._ws_id)
        except click.ClickException:
            raise
        except Exception:
            pass  # fall through to own gold database

    ds = ss.ensure_dataset(tier, schema, table_name, producer_ws_id=producer_ws_id)
    ds_id = ds.get("id")
    if not ds_id:
        click.secho("✗ Dataset creation succeeded but returned no id — check Superset manually.", fg="yellow", err=True)
        raise SystemExit(1)
    chart = ss.ensure_chart(ds_id, table_name)
    click.secho(
        f"✓ Dataset: {schema}.{table_name} (id={ds_id})  "
        f"Chart: {chart.get('slice_name', table_name + ' (table)')} (id={chart.get('id')})",
        fg="green",
    )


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


@charts_group.command("pull")
@click.option("--chart-id", "chart_ids", type=int, multiple=True, help="Chart ID to export (repeatable)")
@click.option("--name", "name_pattern", default=None, help="fnmatch pattern on chart name, e.g. '*revenue*'")
@click.option("-o", "--output", "output_dir", default="charts", show_default=True, help="Output directory")
def charts_pull(chart_ids: tuple, name_pattern: str | None, output_dir: str):
    """Export charts from Superset as chartwright-format YAML.

    \b
    Examples:
      steve charts pull -o charts/              # all charts
      steve charts pull --chart-id 7 -o charts/ # specific ID
      steve charts pull --name '*gold*'          # name pattern
    """
    _load_env()
    from steve_cli.superset.client import _make_superset_client

    ss = _make_superset_client()

    if chart_ids:
        ids = list(chart_ids)
    elif name_pattern:
        matched = ss.list_charts(name_pattern)
        if not matched:
            click.secho(f"No charts match pattern '{name_pattern}'.", fg="yellow")
            return
        ids = [c["id"] for c in matched]
        click.echo(f"Found {len(ids)} chart(s) matching '{name_pattern}'")
    else:
        all_charts = ss.list_charts()
        ids = [c["id"] for c in all_charts]
        if not ids:
            click.secho("No charts found.", fg="yellow")
            return
        click.echo(f"Exporting all {len(ids)} charts")

    chart_data_list = [ss.get_chart(cid) for cid in ids]
    from steve_cli.superset.chartwright_bridge import charts_to_kind_yaml
    spec_yaml = charts_to_kind_yaml(chart_data_list, ss)

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    spec_file = out / "charts.yaml"
    spec_file.write_text(spec_yaml)

    click.secho(f"\n✓ Exported {len(ids)} chart(s) → {spec_file}", fg="green")


@charts_group.command("push")
@click.argument("pattern", default="charts/*.yaml")
def charts_push(pattern: str):
    """Import charts into Superset from chartwright YAML or a .zip bundle.

    PATTERN is a glob for chartwright YAML files, or a path to a .zip file.

    \b
    Examples:
      steve charts push                  # charts/*.yaml (default)
      steve charts push 'charts/*.yaml'  # explicit glob
      steve charts push bundle.zip       # pre-built zip (native Superset format)
    """
    _load_env()
    from steve_cli.superset.client import _make_superset_client

    ss = _make_superset_client()
    cwd = Path.cwd()
    p = Path(pattern)

    # .zip shortcut: use native Superset chart import
    if p.suffix == ".zip" and p.exists():
        click.echo(f"Importing {p} ...")
        ss.import_charts(p.read_bytes(), overwrite=True)
        click.secho("✓ Import complete.", fg="green")
        return

    # kind: Chart YAML: collect all chart docs, build stub spec, resolve, compile, PUT/POST
    import yaml as yaml_lib
    from chartwright.compiler import _chart_params
    from chartwright.spec import load_spec

    from steve_cli.superset.chartwright_bridge import build_resolution, _normalize_dataset_ref

    files = sorted(cwd.glob(pattern))
    if not files:
        click.secho(f"No files matched '{pattern}'", fg="yellow")
        return

    all_chart_docs: list[dict] = []
    for f in files:
        docs = list(yaml_lib.safe_load_all(f.read_text()))
        chart_docs = [d for d in docs if isinstance(d, dict) and d.get("kind") == "Chart"]
        if chart_docs:
            click.echo(f"  Found {len(chart_docs)} Chart doc(s) in {f.relative_to(cwd)}")
        all_chart_docs.extend(chart_docs)

    if not all_chart_docs:
        click.secho("No 'kind: Chart' documents found in matched files.", fg="yellow")
        return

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
            click.echo(f"  ✓ created: {chart.name}")

    click.secho("✓ Push complete.", fg="green")

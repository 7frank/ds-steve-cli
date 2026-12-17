from __future__ import annotations

import fnmatch
import json
from pathlib import Path

import click
import yaml

from . import dashboards_group


def _load_env() -> None:
    from dotenv import load_dotenv
    cwd = Path.cwd()
    for ef in [".env", ".workspaces.env"]:
        load_dotenv(cwd / ef)


def _resolve_chart(name: str, pattern: str | None, ss) -> dict:
    """Find an existing Superset chart by name, with optional glob pattern fallback.

    Tries in order:
      1. Exact name match
      2. Legacy "(table)" suffix  (created before naming cleanup)
      3. User-supplied glob pattern (from YAML chart entry)

    Raises ClickException if nothing is found.
    """
    matches = [c for c in ss.list_charts(name) if c["slice_name"] == name]
    if matches:
        return matches[0]

    if pattern:
        glob_matches = ss.list_charts(pattern)  # list_charts accepts fnmatch pattern
        if glob_matches:
            return glob_matches[0]

    raise click.ClickException(
        f"Chart '{name}' not found in Superset"
        + (f" (also tried pattern '{pattern}')" if pattern else "")
        + ". Run 'steve charts push' first."
    )


def _build_position_json(layout_rows: list[list[str]], chart_id_map: dict[str, int],
                         chart_uuid_map: dict[str, str]) -> dict:
    """Build a Superset grid position_json from layout rows and real chart IDs."""
    pos: dict = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"], "parents": []},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
    }
    row_ids: list[str] = []

    for row_idx, row in enumerate(layout_rows):
        row_id = f"ROW-sdc-{row_idx + 1}"
        row_ids.append(row_id)
        chart_comp_ids: list[str] = []
        width = max(1, 12 // len(row)) if row else 12

        for chart_name in row:
            chart_id = chart_id_map[chart_name]
            chart_uuid = chart_uuid_map.get(chart_name, "")
            comp_id = f"CHART-sdc-{chart_uuid.replace('-', '')[:10]}"
            pos[comp_id] = {
                "type": "CHART",
                "id": comp_id,
                "children": [],
                "parents": ["ROOT_ID", "GRID_ID", row_id],
                "meta": {
                    "chartId": chart_id,
                    "height": 40,
                    "sliceName": chart_name,
                    "uuid": chart_uuid,
                    "width": width,
                },
            }
            chart_comp_ids.append(comp_id)

        pos[row_id] = {
            "type": "ROW",
            "id": row_id,
            "children": chart_comp_ids,
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }

    pos["GRID_ID"]["children"] = row_ids
    return pos


@dashboards_group.command("pull")
@click.option("--dashboard-id", "dashboard_ids", type=int, multiple=True,
              help="Dashboard ID to export (repeatable)")
@click.option("--name", "name_pattern", default=None,
              help="fnmatch pattern on dashboard title, e.g. '*Cockpit*'")
@click.option("-o", "--output", "output_dir", default="charts", show_default=True,
              help="Output directory")
def dashboards_pull(dashboard_ids: tuple, name_pattern: str | None, output_dir: str):
    """Export dashboards from Superset as kind: Dashboard YAML.

    \b
    Examples:
      steve dashboards pull -o charts/
      steve dashboards pull --name '*Cockpit*'
      steve dashboards pull --dashboard-id 1
    """
    _load_env()
    from chartwright.decompile import decompile_bundle, live_dataset_lookup
    from steve_cli.superset.client import _make_superset_client
    from steve_cli.superset.chartwright_bridge import dataset_lookup_adapter

    ss = _make_superset_client()

    if dashboard_ids:
        ids = list(dashboard_ids)
    elif name_pattern:
        matched = ss.list_dashboards(name_pattern)
        if not matched:
            click.secho(f"No dashboards match pattern '{name_pattern}'.", fg="yellow")
            return
        ids = [d["id"] for d in matched]
        click.echo(f"Found {len(ids)} dashboard(s) matching '{name_pattern}'")
    else:
        all_dashboards = ss.list_dashboards()
        ids = [d["id"] for d in all_dashboards]
        if not ids:
            click.secho("No dashboards found.", fg="yellow")
            return
        click.echo(f"Exporting all {len(ids)} dashboard(s)")

    adapter = dataset_lookup_adapter(ss)
    lookup = live_dataset_lookup(adapter)

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    docs: list[dict] = []
    for did in ids:
        click.echo(f"  Decompiling dashboard id={did} ...")
        zip_bytes = ss.export_dashboard(did)
        result = decompile_bundle(zip_bytes, lookup)
        if result.losses:
            for loss in result.losses:
                click.secho(f"    ⚠ {loss.where}: {loss.what}", fg="yellow")
        spec_dict = result.spec
        spec_dict["kind"] = "Dashboard"
        ordered = {"kind": spec_dict.pop("kind"), **spec_dict}
        docs.append(ordered)

    if len(docs) == 1 and name_pattern:
        slug = docs[0].get("dashboard", {}).get("slug", f"dashboard_{ids[0]}")
        out_file = out / f"{slug}.yaml"
    else:
        out_file = out / "dashboards.yaml"

    out_file.write_text(
        yaml.dump_all(docs, sort_keys=False, default_flow_style=False, allow_unicode=True,
                      explicit_start=True)
    )
    click.secho(f"\n✓ Exported {len(ids)} dashboard(s) → {out_file}", fg="green")


def _do_dashboards_push(all_dashboard_docs: list[dict], all_docs: list[dict]) -> None:
    """Core dashboard push logic — called by both `dashboards push` and `steve push`."""
    from steve_cli.superset.client import _make_superset_client
    from steve_cli.superset.chartwright_bridge import (
        _normalize_dataset_ref,
        build_dashboard_bundle,
        load_spec,
    )

    ss = _make_superset_client()

    chart_registry: dict[str, dict] = {
        d["name"]: {k: v for k, v in d.items() if k != "kind"}
        for d in all_docs if d.get("kind") == "Chart" and d.get("name")
    }

    click.echo(f"  Found {len(all_dashboard_docs)} Dashboard doc(s), "
               f"chart registry: {len(chart_registry)} charts")

    for doc in all_dashboard_docs:
        dashboard_meta = doc.get("dashboard", {})
        title = dashboard_meta.get("title", "<unnamed>")
        slug = dashboard_meta.get("slug")

        chart_entries: list[tuple[str, str | None]] = []
        for entry in doc.get("charts", []):
            if isinstance(entry, str):
                chart_entries.append((entry, None))
            elif isinstance(entry, dict):
                chart_entries.append((entry["name"], entry.get("pattern")))

        click.echo(f"  Pushing dashboard: {title}")

        for name, glob_pattern in chart_entries:
            chart = _resolve_chart(name, glob_pattern, ss)
            actual_name = chart["slice_name"]
            suffix = f" (was '{actual_name}')" if actual_name != name else ""
            click.echo(f"    resolved: {name}{suffix} → id={chart['id']}")

        full_charts = []
        for name, _ in chart_entries:
            if name not in chart_registry:
                raise click.ClickException(
                    f"Chart '{name}' found in Superset but not in kind: Chart registry. "
                    "Add a kind: Chart doc for it in the matched YAML files."
                )
            chart_spec = chart_registry[name].copy()
            if "dataset" in chart_spec:
                chart_spec["dataset"] = _normalize_dataset_ref(chart_spec["dataset"])
            full_charts.append(chart_spec)

        # Normalize filter datasets the same way chart datasets are normalized
        raw_filters = doc.get("filters") or []
        normalized_filters = []
        for f in raw_filters:
            f = dict(f)
            if "dataset" in f:
                f["dataset"] = _normalize_dataset_ref(f["dataset"])
            normalized_filters.append(f)

        spec_dict = {
            "spec_version": "1",
            "dashboard": {"title": title, "slug": slug},
            "charts": full_charts,
            "layout": doc.get("layout", {}),
        }
        if normalized_filters:
            spec_dict["filters"] = normalized_filters
        spec = load_spec(spec_dict)
        bundle = build_dashboard_bundle(spec, ss)
        ss.import_dashboard_bundle(bundle, overwrite=True)
        click.echo(f"  ✓ pushed: {title}")


@dashboards_group.command("push")
@click.argument("pattern", default="charts/*.yaml")
def dashboards_push(pattern: str):
    """Create or update Superset dashboards from kind: Dashboard YAML.

    PATTERN is a glob for YAML files containing kind: Dashboard documents.

    \b
    Examples:
      steve dashboards push                   # charts/*.yaml (default)
      steve dashboards push 'charts/*.yaml'
    """
    _load_env()
    cwd = Path.cwd()

    files = sorted(cwd.glob(pattern))
    if not files:
        click.secho(f"No files matched '{pattern}'", fg="yellow")
        return

    all_docs: list[dict] = []
    for f in files:
        all_docs.extend(d for d in yaml.safe_load_all(f.read_text()) if isinstance(d, dict))

    all_dashboard_docs = [d for d in all_docs if d.get("kind") == "Dashboard"]
    if not all_dashboard_docs:
        click.secho("No 'kind: Dashboard' documents found in matched files.", fg="yellow")
        return

    _do_dashboards_push(all_dashboard_docs, all_docs)

    click.secho("✓ Push complete.", fg="green")

"""Top-level `steve push` command — processes kind: Chart and kind: Dashboard docs
from the same YAML file(s) in a single pass: charts first, dashboards second."""
from __future__ import annotations

from pathlib import Path

import click
import yaml


@click.command("push")
@click.argument("pattern", default="charts/*.yaml")
def push(pattern: str):
    """Create/update Superset charts and dashboards from kind: Chart / kind: Dashboard YAML.

    Processes all document kinds found in PATTERN in the right order:
    kind: Chart docs first (ensures datasets, creates/updates charts),
    then kind: Dashboard docs (bundle import with chart linking).

    \b
    Examples:
      steve push                   # charts/*.yaml (default)
      steve push 'charts/*.yaml'
    """
    from dotenv import load_dotenv
    cwd = Path.cwd()
    for ef in [".env", ".workspaces.env"]:
        load_dotenv(cwd / ef)

    files = sorted(cwd.glob(pattern))
    if not files:
        click.secho(f"No files matched '{pattern}'", fg="yellow")
        return

    all_docs: list[dict] = []
    for f in files:
        all_docs.extend(d for d in yaml.safe_load_all(f.read_text()) if isinstance(d, dict))

    chart_docs = [d for d in all_docs if d.get("kind") == "Chart"]
    dashboard_docs = [d for d in all_docs if d.get("kind") == "Dashboard"]

    if not chart_docs and not dashboard_docs:
        click.secho("No kind: Chart or kind: Dashboard documents found.", fg="yellow")
        return

    if chart_docs:
        from steve_cli.charts.commands import _do_charts_push
        _do_charts_push(chart_docs)

    if dashboard_docs:
        from steve_cli.dashboards.commands import _do_dashboards_push
        _do_dashboards_push(dashboard_docs, all_docs)
        click.secho("✓ Push complete.", fg="green")
    elif chart_docs:
        click.secho("✓ Push complete.", fg="green")

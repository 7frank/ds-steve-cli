"""steve vkg — runtime management of VKG instances on the control plane."""
from __future__ import annotations

import os
import sys

import click
import requests


def _vkg_url(ctx_url: str | None) -> str:
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)
    load_dotenv(".workspaces.env", override=False)
    if ctx_url is None:
        ctx_url = (
            os.getenv("VKG_CONTROL_PLANE_URL")
            or os.getenv("ONTOP_SIDECAR_URL")
            or _resolve_vkg_service_url()
            or "http://localhost:18081"
        )
    return ctx_url.rstrip("/")


def _resolve_vkg_service_url() -> str | None:
    try:
        from steve_cli.auth import get_service_url
        return get_service_url("vkg", os.getenv("WORKSPACE_ID"))
    except Exception:
        return None


def _vkg_token() -> str:
    """Return the workspace STP token for VKG control plane requests through the auth proxy."""
    try:
        from steve_cli.auth import get_token
        return get_token(os.getenv("WORKSPACE_ID")) or ""
    except Exception:
        return ""


def _get(url: str, token: str = "", **kwargs) -> requests.Response:
    headers = kwargs.pop("headers", {})
    if token:
        headers.setdefault("Authorization", f"Bearer {token}")
    try:
        return requests.get(url, timeout=10, headers=headers, **kwargs)
    except requests.exceptions.ConnectionError:
        click.secho(f"Cannot reach VKG control plane at {url}", fg="red", err=True)
        sys.exit(1)


def _post(url: str, token: str = "", **kwargs) -> requests.Response:
    headers = kwargs.pop("headers", {})
    if token:
        headers.setdefault("Authorization", f"Bearer {token}")
    try:
        return requests.post(url, timeout=30, headers=headers, **kwargs)
    except requests.exceptions.ConnectionError:
        click.secho(f"Cannot reach VKG control plane at {url}", fg="red", err=True)
        sys.exit(1)


def _delete(url: str, token: str = "", **kwargs) -> requests.Response:
    headers = kwargs.pop("headers", {})
    if token:
        headers.setdefault("Authorization", f"Bearer {token}")
    try:
        return requests.delete(url, timeout=10, headers=headers, **kwargs)
    except requests.exceptions.ConnectionError:
        click.secho(f"Cannot reach VKG control plane at {url}", fg="red", err=True)
        sys.exit(1)


def _status_color(s: str) -> str:
    colors = {"running": "green", "starting": "yellow", "error": "red", "stopped": "white"}
    return click.style(s, fg=colors.get(s, "white"))


@click.group("vkg")
@click.option("--vkg-url", envvar="VKG_CONTROL_PLANE_URL", default=None)
@click.pass_context
def vkg(ctx: click.Context, vkg_url: str | None):
    """Manage VKG instances on the control plane."""
    from dotenv import load_dotenv
    load_dotenv(".env", override=False)
    load_dotenv(".workspaces.env", override=False)
    ctx.ensure_object(dict)
    ctx.obj["url"] = vkg_url
    ctx.obj["token"] = _vkg_token()


@vkg.command("ls")
@click.pass_context
def ls_cmd(ctx: click.Context):
    """List all VKG instances and their status."""
    base = _vkg_url(ctx.obj["url"])
    r = _get(f"{base}/vkg", token=ctx.obj["token"])
    r.raise_for_status()
    instances = r.json()
    if not instances:
        click.echo("No VKG instances found.")
        return
    click.echo(f"{'NAME':<20} {'STATUS':<12} {'CONCEPTS':>8} {'ENTITIES':>8} {'PROPS':>6}  SPARQL")
    click.echo("-" * 80)
    for i in instances:
        sparql = i.get("sparql_url") or "-"
        concepts = i.get("concept_count") or "-"
        entities = i.get("entity_count") or "-"
        props = i.get("property_count") or "-"
        click.echo(
            f"{i['name']:<20} {_status_color(i['status']):<21} {str(concepts):>8} {str(entities):>8} {str(props):>6}  {sparql}"
        )
        if i["status"] == "error":
            click.secho(f"  {'':20} hint: run `steve vkg logs {i['name']}` to see why", dim=True)


@vkg.command("status")
@click.argument("name")
@click.pass_context
def status_cmd(ctx: click.Context, name: str):
    """Show detailed status of a VKG instance."""
    base = _vkg_url(ctx.obj["url"])
    r = _get(f"{base}/vkg/{name}/status", token=ctx.obj["token"])
    if r.status_code == 404:
        click.secho(f"VKG '{name}' not found.", fg="red", err=True)
        sys.exit(1)
    r.raise_for_status()
    d = r.json()
    click.echo(f"name:      {d['name']}")
    click.echo(f"status:    {_status_color(d['status'])}")
    click.echo(f"port:      {d.get('port') or '-'}")
    click.echo(f"sparql:    {d.get('sparql_url') or '-'}")
    if d.get("error"):
        click.secho(f"error:     {d['error']}", fg="red")


@vkg.command("start")
@click.argument("name")
@click.pass_context
def start_cmd(ctx: click.Context, name: str):
    """Start a stopped VKG instance."""
    base = _vkg_url(ctx.obj["url"])
    r = _post(f"{base}/vkg/{name}/start", token=ctx.obj["token"])
    if r.status_code == 404:
        click.secho(f"VKG '{name}' not found. Upload artifacts first.", fg="red", err=True)
        sys.exit(1)
    r.raise_for_status()
    d = r.json()
    if d["status"] == "error":
        click.secho(f"✗ {name}: failed to start — run `steve vkg logs {name}` for details", fg="red", err=True)
        if d.get("error"):
            click.secho(f"  {d['error']}", fg="red", err=True)
        sys.exit(1)
    click.secho(f"✓ {name}: {d['status']} (port {d['port']})", fg="green")


@vkg.command("stop")
@click.argument("name")
@click.pass_context
def stop_cmd(ctx: click.Context, name: str):
    """Stop a running VKG instance."""
    base = _vkg_url(ctx.obj["url"])
    r = _post(f"{base}/vkg/{name}/stop", token=ctx.obj["token"])
    if r.status_code == 404:
        click.secho(f"VKG '{name}' not found.", fg="red", err=True)
        sys.exit(1)
    r.raise_for_status()
    click.secho(f"✓ {name}: stopped", fg="yellow")


@vkg.command("sparql")
@click.argument("name")
@click.argument("query")
@click.option("--format", "fmt", default="table", type=click.Choice(["table", "json"]), show_default=True)
@click.pass_context
def sparql_cmd(ctx: click.Context, name: str, query: str, fmt: str):
    """Run a SPARQL query against a named VKG instance."""
    base = _vkg_url(ctx.obj["url"])
    r = _get(
        f"{base}/vkg/{name}/sparql",
        token=ctx.obj["token"],
        params={"query": query},
        headers={"Accept": "application/sparql-results+json"},
    )
    if r.status_code == 503:
        click.secho(f"VKG '{name}' is not running.", fg="red", err=True)
        sys.exit(1)
    r.raise_for_status()
    data = r.json()
    if fmt == "json":
        import json
        click.echo(json.dumps(data, indent=2))
        return
    vars_ = data.get("head", {}).get("vars", [])
    bindings = data.get("results", {}).get("bindings", [])
    if not bindings:
        click.echo("(no results)")
        return
    rows = [[b.get(v, {}).get("value", "") for v in vars_] for b in bindings]
    col_widths = [max(len(v), max((len(r[i]) for r in rows), default=0)) for i, v in enumerate(vars_)]
    header = "  ".join(v.ljust(col_widths[i]) for i, v in enumerate(vars_))
    sep = "  ".join("-" * w for w in col_widths)
    click.echo(header)
    click.echo(sep)
    for row in rows:
        click.echo("  ".join(row[i].ljust(col_widths[i]) for i in range(len(vars_))))
    click.echo(f"\n{len(bindings)} row(s)")


@vkg.command("delete")
@click.argument("name")
@click.pass_context
def delete_cmd(ctx: click.Context, name: str):
    """Stop and permanently remove a VKG slot and its artifacts."""
    base = _vkg_url(ctx.obj["url"])
    r = _delete(f"{base}/vkg/{name}", token=ctx.obj["token"])
    if r.status_code == 404:
        click.secho(f"VKG '{name}' not found.", fg="red", err=True)
        sys.exit(1)
    if r.status_code not in (200, 204):
        click.secho(f"Delete failed: {r.status_code} {r.text[:200]}", fg="red", err=True)
        sys.exit(1)
    click.secho(f"✓ {name}: deleted", fg="yellow")


@vkg.command("logs")
@click.argument("name")
@click.option("--lines", "-n", default=50, show_default=True)
@click.pass_context
def logs_cmd(ctx: click.Context, name: str, lines: int):
    """Show Ontop process logs for a named VKG instance."""
    base = _vkg_url(ctx.obj["url"])
    r = _get(f"{base}/vkg/{name}/logs", token=ctx.obj["token"], params={"lines": lines})
    if r.status_code == 404:
        click.secho(r.json().get("detail", f"VKG '{name}' not found."), fg="red", err=True)
        sys.exit(1)
    r.raise_for_status()
    for line in r.json().get("lines", []):
        click.echo(line)

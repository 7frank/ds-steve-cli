import click


@click.group("charts")
def charts_group():
    """Manage Superset datasets and charts for this workspace."""


from . import commands  # noqa: E402, F401 — registers commands on charts_group

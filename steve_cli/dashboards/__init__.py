import click


@click.group("dashboards")
def dashboards_group():
    """Manage Superset dashboards for this workspace."""


from . import commands  # noqa: registers commands on dashboards_group

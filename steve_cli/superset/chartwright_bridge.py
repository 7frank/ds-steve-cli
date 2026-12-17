"""Bridge between chartwright's internal spec models and our Bearer-token SupersetClient.

Uses chartwright's Python classes directly — no CLI, no username/password auth.
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import yaml
from chartwright.compiler import VIZ_TYPE, _chart_params
from chartwright.resolver import Resolution, ResolvedDataset, ResolutionError
from chartwright.spec import DashboardSpec, load_spec  # noqa: F401 — re-exported for callers

if TYPE_CHECKING:
    from .client import SupersetClient

# Reverse VIZ_TYPE: Superset viz_type string → chartwright chart type name.
_VIZ_TO_TYPE: dict[str, str] = {}
for _cw, _viz in VIZ_TYPE.items():
    _VIZ_TO_TYPE.setdefault(_viz, _cw)

_DB_NAME_RE = re.compile(r'^(.+?)\s+(Gold|Silver|Bronze)\s+\(workspace-', re.IGNORECASE)


def _parse_db_name(db_name: str) -> tuple[str, str] | None:
    """Parse a Superset database name into (workspace_name, tier).

    E.g. 'mittelwerk-sales Gold (workspace-uuid-trino)' → ('mittelwerk-sales', 'gold').
    Returns None if the name doesn't match the expected pattern.
    """
    m = _DB_NAME_RE.match(db_name)
    if not m:
        return None
    return m.group(1), m.group(2).lower()


def _normalize_dataset_ref(ds_dict: dict) -> dict:
    """Convert {workspace, tier, schema, table} → {database, schema, table} for chartwright.

    chartwright's DatasetRef has extra='forbid', so workspace/tier must be stripped before
    load_spec. The placeholder 'workspace:<name>/<tier>' is used as the internal key.
    Pass-through for refs that already have 'database'.
    """
    if "workspace" in ds_dict or "tier" in ds_dict:
        workspace = ds_dict.get("workspace", "unknown")
        tier = ds_dict.get("tier", "bronze")
        normalized = {k: v for k, v in ds_dict.items() if k not in ("workspace", "tier")}
        normalized["database"] = f"workspace:{workspace}/{tier}"
        return normalized
    return ds_dict


def chart_data_to_spec_dict(
    chart_data: dict,
    table_name: str,
    workspace_name: str | None = None,
    tier: str | None = None,
    schema_name: str | None = None,
) -> dict:
    """Convert one Superset chart API result into a kind: Chart spec dict."""
    params = json.loads(chart_data.get("params") or "{}")
    viz_type = params.get("viz_type", "table")
    cw_type = _VIZ_TO_TYPE.get(viz_type, "table")

    dataset: dict = {"table": table_name}
    if workspace_name and tier:
        dataset["workspace"] = workspace_name
        dataset["tier"] = tier
    if schema_name:
        dataset["schema"] = schema_name

    # Strip legacy "(table)" suffix — type field already carries that information
    raw_name = chart_data["slice_name"]
    name = raw_name.removesuffix(" (table)") if raw_name.endswith(" (table)") else raw_name

    spec: dict = {
        "name": name,
        "type": cw_type,
        "dataset": dataset,
    }

    if cw_type == "table":
        all_cols = params.get("all_columns") or []
        metrics = params.get("metrics") or []
        groupby = params.get("groupby") or []
        if all_cols:
            spec["columns"] = all_cols
        if metrics:
            spec["metrics"] = [
                m if isinstance(m, str) else (m.get("label") or str(m))
                for m in metrics
            ]
        if groupby:
            spec["groupby"] = groupby

    return spec


def _resolve_chart_dataset(
    cd: dict, ss: "SupersetClient"
) -> tuple[str, str | None, str | None, str | None]:
    """Return (table_name, workspace_name, tier, schema_name) for a Superset chart API result."""
    params = json.loads(cd.get("params") or "{}")
    datasource = params.get("datasource", "")
    ds_id_str = datasource.split("__")[0] if "__" in datasource else None
    ds_id = int(ds_id_str) if ds_id_str and ds_id_str.isdigit() else cd.get("datasource_id")

    if ds_id:
        try:
            ds = ss.get_dataset(int(ds_id))
            table_name = ds.get("table_name", "unknown")
            schema_name = ds.get("schema") or None
            db_name = (ds.get("database") or {}).get("database_name", "")
            parsed = _parse_db_name(db_name) if db_name else None
            if parsed:
                workspace_name, tier = parsed
                return table_name, workspace_name, tier, schema_name
            return table_name, None, None, schema_name
        except Exception:
            pass
    return "unknown", None, None, None


def charts_to_kind_yaml(chart_data_list: list[dict], ss: "SupersetClient") -> str:
    """Convert Superset chart API results to multi-document YAML with kind: Chart documents."""
    docs = []
    for cd in chart_data_list:
        table_name, workspace_name, tier, schema_name = _resolve_chart_dataset(cd, ss)
        spec = chart_data_to_spec_dict(cd, table_name, workspace_name, tier, schema_name)
        doc = {"kind": "Chart", **spec}
        docs.append(doc)
    return yaml.dump_all(docs, sort_keys=False, default_flow_style=False, allow_unicode=True,
                         explicit_start=True)


def dataset_lookup_adapter(ss: "SupersetClient"):
    """Create an adapter compatible with chartwright's live_dataset_lookup."""

    class _Adapter:
        def get(self, path: str, **params) -> dict:
            q_param = params.pop("q", None)
            kw: dict = {}
            if q_param is not None:
                import json as _json
                q_encoded = (_json.dumps(q_param)
                             .replace("%", "\\u0025")
                             .replace("&", "\\u0026")
                             .replace("+", "\\u002b"))
                kw["params"] = {"q": q_encoded}
            r = ss._get(path, **kw)
            r.raise_for_status()
            return r.json()

    return _Adapter()


def portable_dataset_lookup(ss: "SupersetClient"):
    """UUID → {workspace, tier, schema, table} — portable across Superset installs.

    Wraps live_dataset_lookup and converts internal Superset database names
    (e.g. 'mittelwerk-sales Gold (workspace-...)') back to {workspace, tier} refs.
    Falls back to the raw database-name format if _parse_db_name can't match.
    """
    from chartwright.decompile import live_dataset_lookup
    adapter = dataset_lookup_adapter(ss)
    raw_lookup = live_dataset_lookup(adapter)

    def lookup(u: str) -> dict | None:
        ds = raw_lookup(u)
        if ds is None:
            return None
        db_name = ds.get("database") or ""
        parsed = _parse_db_name(db_name) if db_name else None
        if parsed:
            workspace_name, tier = parsed
            return {
                "workspace": workspace_name,
                "tier": tier,
                "schema": ds.get("schema"),
                "table": ds["table"],
            }
        return ds

    lookup.truncated = 0
    return lookup


def build_dashboard_bundle(spec: "DashboardSpec", ss: "SupersetClient") -> bytes:
    """Compile a DashboardSpec into a Superset import ZIP using our API client."""
    from chartwright import ids as cw_ids
    from chartwright.compiler import compile_bundle
    import io
    import zipfile

    resolution = build_resolution(spec, ss)
    if not resolution.ok:
        details = "; ".join(e.detail for e in resolution.errors)
        raise RuntimeError(f"Resolution failed: {details}")

    # Adopt real Superset chart UUIDs so the bundle references existing charts
    # rather than creating blank ones (chartwright generates deterministic UUIDs from
    # slug+name which won't match UUIDs assigned when charts were created via the REST API).
    adopted_charts: dict[str, str] = {}
    for chart in spec.charts:
        candidates = [c for c in ss.list_charts(chart.name) if c["slice_name"] == chart.name]
        if candidates:
            chart_uuid = ss.get_chart(candidates[0]["id"]).get("uuid")
            if chart_uuid:
                adopted_charts[chart.name] = chart_uuid

    if adopted_charts:
        slug = spec.dashboard.slug or "dashboard"
        # Reuse existing dashboard UUID if the dashboard was already imported
        dashboard_uuid = str(cw_ids.dashboard_uuid(slug))
        existing = [d for d in ss.list_dashboards() if d.get("slug") == slug]
        if existing:
            dashboard_uuid = str(existing[0].get("uuid") or dashboard_uuid)

        spec_dict = spec.model_dump(by_alias=True)
        spec_dict["dashboard"]["adopted"] = {
            "dashboard_uuid": dashboard_uuid,
            "slug": slug,
            "charts": adopted_charts,
        }
        spec = load_spec(spec_dict)

    extra_files: dict[str, bytes] = {}
    # Export charts (not datasets — /api/v1/dataset/export/ returns 403) to get the
    # dataset + database YAML files needed for the bundle importer to link charts.
    seen_chart_ids: set[int] = set()
    for chart in spec.charts:
        candidates = [c for c in ss.list_charts(chart.name) if c["slice_name"] == chart.name]
        if not candidates:
            continue
        chart_id = candidates[0]["id"]
        if chart_id in seen_chart_ids:
            continue
        seen_chart_ids.add(chart_id)
        try:
            chart_zip_bytes = ss.export_chart(chart_id)
            with zipfile.ZipFile(io.BytesIO(chart_zip_bytes)) as zf:
                for name in zf.namelist():
                    if "/datasets/" in name or "/databases/" in name:
                        parts = name.split("/", 1)
                        rel = parts[1] if len(parts) > 1 else name
                        extra_files[rel] = zf.read(name)
        except Exception:
            pass

    return compile_bundle(spec, resolution, extra_files if extra_files else None)


def build_resolution(spec: DashboardSpec, ss: "SupersetClient") -> Resolution:
    """Build a chartwright Resolution by resolving datasets via our Bearer-token API client."""
    from chartwright.spec import DATASET_FILTER_TYPES
    res = Resolution()
    cache: dict[str, ResolvedDataset | None] = {}

    def _resolve_ref(ref: "DatasetRef", owner: str) -> None:
        key = ref.key()
        if key in cache:
            if cache[key] is not None:
                res.datasets[key] = cache[key]
            return

        datasets = ss.find_datasets_by_name(ref.table)
        if ref.schema_:
            datasets = [d for d in datasets if d.get("schema") == ref.schema_]

        if not datasets:
            res.errors.append(ResolutionError(
                "dataset_not_found", owner, ref.table,
                f"no dataset named {ref.table!r}",
            ))
            cache[key] = None
            return

        if len(datasets) > 1:
            res.errors.append(ResolutionError(
                "dataset_ambiguous", owner, ref.table,
                f"{len(datasets)} datasets named {ref.table!r}",
                [str(d.get("id")) for d in datasets],
            ))
            cache[key] = None
            return

        ds_summary = datasets[0]
        ds_id = ds_summary["id"]
        full = ss.get_dataset(ds_id)

        columns = [c["column_name"] for c in full.get("columns", []) if c.get("column_name")]
        metrics = [m["metric_name"] for m in full.get("metrics", []) if m.get("metric_name")]
        temporal = [
            c["column_name"] for c in full.get("columns", [])
            if c.get("column_name") and (c.get("is_dttm") or c.get("type_generic") == 2)
        ]
        db_info = full.get("database") or {}

        resolved = ResolvedDataset(
            id=ds_id,
            uuid=str(ds_summary.get("uuid", "")),
            table=full.get("table_name", ref.table),
            schema=full.get("schema"),
            database_name=db_info.get("database_name", ""),
            columns=columns,
            metrics=metrics,
            main_dttm_col=full.get("main_dttm_col"),
            temporal_columns=temporal,
        )
        cache[key] = resolved
        res.datasets[key] = resolved

    for chart in spec.charts:
        _resolve_ref(chart.dataset, chart.name)

    for f in spec.filters:
        if f.type in DATASET_FILTER_TYPES:
            _resolve_ref(f.dataset, f"filter:{f.name}")

    return res

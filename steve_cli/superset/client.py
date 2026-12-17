from __future__ import annotations

import os
import urllib.parse

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class SupersetClient:
    def __init__(self, ws_id: str, token: str, superset_base: str):
        self.base = superset_base.rstrip("/")
        self._ws_id = ws_id
        self._token = token
        self.session = requests.Session()
        # Establish UI session cookie — Bearer is still sent on every request
        resp = self.session.get(
            f"{self.base}/login/",
            headers=self._auth(),
            verify=False,
            timeout=15,
        )
        resp.raise_for_status()

    def _auth(self, extra: dict | None = None) -> dict:
        h = {"Authorization": f"Bearer {self._token}"}
        if extra:
            h.update(extra)
        return h

    def _get(self, path: str, **kw) -> requests.Response:
        kw.setdefault("verify", False)
        kw.setdefault("timeout", 15)
        kw["headers"] = self._auth(kw.get("headers"))
        return self.session.get(f"{self.base}{path}", **kw)

    def _post(self, path: str, **kw) -> requests.Response:
        kw.setdefault("verify", False)
        kw.setdefault("timeout", 30)
        kw["headers"] = self._auth(kw.get("headers", {"Content-Type": "application/json"}))
        return self.session.post(f"{self.base}{path}", **kw)

    def find_database(self, tier: str, producer_ws_id: str | None = None) -> dict | None:
        ws_id = producer_ws_id or self._ws_id
        # Gold uses legacy key '-trino' to match TypeScript trinoDbKey()
        name_frag = f"workspace-{ws_id}-trino" if tier == "gold" else f"workspace-{ws_id}-{tier}"
        encoded = urllib.parse.quote(name_frag)
        r = self._get(f"/api/v1/database/?q=(filters:!((col:database_name,opr:ct,value:{encoded})))")
        r.raise_for_status()
        for db in r.json().get("result", []):
            if name_frag in db.get("database_name", ""):
                return db
        return None

    def ensure_dataset(self, tier: str, schema: str, table_name: str, producer_ws_id: str | None = None) -> dict:
        db = self.find_database(tier, producer_ws_id=producer_ws_id)
        if not db:
            raise RuntimeError(f"Superset Trino database for tier '{tier}' not found")
        db_id = db["id"]
        r = self._get(
            f"/api/v1/dataset/?q=(filters:!("
            f"(col:database,opr:rel_o_m,value:{db_id}),"
            f"(col:table_name,opr:eq,value:{urllib.parse.quote(table_name)}),"
            f"(col:schema,opr:eq,value:{urllib.parse.quote(schema)})))"
        )
        r.raise_for_status()
        for ds in r.json().get("result", []):
            if ds.get("table_name") == table_name and ds.get("schema") == schema:
                return ds
        r = self._post(
            "/api/v1/dataset/",
            json={"database": db_id, "schema": schema, "table_name": table_name},
        )
        if r.status_code == 422:
            if "already exists" in r.text:
                # Dataset exists but isn't visible to the current user (e.g. consumer role not yet
                # provisioned). Broaden the search: drop schema filter and match by table_name only.
                r2 = self._get(
                    f"/api/v1/dataset/?q=(filters:!("
                    f"(col:database,opr:rel_o_m,value:{db_id}),"
                    f"(col:table_name,opr:eq,value:{urllib.parse.quote(table_name)})))"
                )
                r2.raise_for_status()
                for ds in r2.json().get("result", []):
                    if ds.get("table_name") == table_name:
                        return ds
                raise RuntimeError(
                    f"Dataset {table_name} already exists in Superset (db={db_id}) "
                    "but is not visible to this workspace."
                )
            if "could not be found" in r.text:
                raise RuntimeError(
                    f"Table {table_name} not found in Trino — has the producer workspace published it?"
                )
        r.raise_for_status()
        return r.json().get("data") or r.json().get("result") or {}

    def list_datasets(self, tier: str) -> list[dict]:
        db = self.find_database(tier)
        if not db:
            return []
        db_id = db["id"]
        r = self._get(f"/api/v1/dataset/?q=(filters:!((col:database,opr:rel_o_m,value:{db_id})))")
        r.raise_for_status()
        return r.json().get("result", [])

    def _put(self, path: str, **kw) -> requests.Response:
        kw.setdefault("verify", False)
        kw.setdefault("timeout", 30)
        kw["headers"] = self._auth(kw.get("headers", {"Content-Type": "application/json"}))
        return self.session.put(f"{self.base}{path}", **kw)

    def _delete(self, path: str, **kw) -> requests.Response:
        kw.setdefault("verify", False)
        kw.setdefault("timeout", 30)
        kw["headers"] = self._auth(kw.get("headers", {}))
        return self.session.delete(f"{self.base}{path}", **kw)

    def get_dataset(self, dataset_id: int) -> dict:
        r = self._get(f"/api/v1/dataset/{dataset_id}")
        r.raise_for_status()
        return r.json().get("result", {})

    def _build_table_params(self, dataset_id: int) -> str:
        import json
        try:
            ds = self.get_dataset(dataset_id)
            cols = [c["column_name"] for c in ds.get("columns", []) if c.get("column_name")]
        except Exception:
            cols = []
        return json.dumps({
            "query_mode": "raw",
            "all_columns": cols,
            "row_limit": 1000,
            "order_desc": True,
        })

    def list_charts(self, name_pattern: str | None = None) -> list[dict]:
        """Return charts visible to the current user, optionally filtered by fnmatch on slice_name."""
        import fnmatch
        page, page_size, results = 0, 100, []
        while True:
            r = self._get(f"/api/v1/chart/?q=(page:{page},page_size:{page_size})")
            r.raise_for_status()
            data = r.json()
            batch = data.get("result", [])
            results.extend(batch)
            if len(results) >= data.get("count", 0) or not batch:
                break
            page += 1
        if name_pattern:
            results = [c for c in results if fnmatch.fnmatch(c.get("slice_name", ""), name_pattern)]
        return results

    def export_charts(self, chart_ids: list[int]) -> bytes:
        ids_part = ",".join(str(i) for i in chart_ids)
        rison = f"!({ids_part})"
        r = self._get(f"/api/v1/chart/export/?q={urllib.parse.quote(rison)}")
        r.raise_for_status()
        return r.content

    def import_charts(self, zip_bytes: bytes, overwrite: bool = True) -> None:
        import io
        r = self.session.post(
            f"{self.base}/api/v1/chart/import/",
            files={"formData": ("bundle.zip", io.BytesIO(zip_bytes), "application/zip")},
            data={"overwrite": str(overwrite).lower()},
            headers=self._auth(),
            verify=False,
            timeout=60,
        )
        r.raise_for_status()

    def get_chart(self, chart_id: int) -> dict:
        r = self._get(f"/api/v1/chart/{chart_id}")
        r.raise_for_status()
        return r.json().get("result", {})

    def find_datasets_by_name(self, table_name: str) -> list[dict]:
        import json as _json
        q = _json.dumps({
            "filters": [{"col": "table_name", "opr": "eq", "value": table_name}],
            "columns": ["id", "table_name", "schema", "uuid", "database"],
            "page_size": 100,
        })
        r = self._get(f"/api/v1/dataset/?q={urllib.parse.quote(q)}")
        r.raise_for_status()
        return r.json().get("result", [])

    def update_chart(self, chart_id: int, payload: dict) -> dict:
        r = self._put(f"/api/v1/chart/{chart_id}", json=payload)
        r.raise_for_status()
        return r.json()

    def ensure_chart(self, dataset_id: int, table_name: str) -> dict:
        slice_name = table_name
        legacy_name = f"{table_name} (table)"
        params = self._build_table_params(dataset_id)
        r = self._get(f"/api/v1/chart/?q=(filters:!((col:datasource_id,opr:eq,value:{dataset_id})))")
        r.raise_for_status()
        for chart in r.json().get("result", []):
            if chart.get("slice_name") in (slice_name, legacy_name):
                payload: dict = {"params": params}
                if chart.get("slice_name") == legacy_name:
                    payload["slice_name"] = slice_name  # rename legacy on first touch
                self._put(f"/api/v1/chart/{chart['id']}", json=payload)
                return chart
        r = self._post(
            "/api/v1/chart/",
            json={
                "datasource_id": dataset_id,
                "datasource_type": "table",
                "viz_type": "table",
                "slice_name": slice_name,
                "params": params,
            },
        )
        r.raise_for_status()
        body = r.json()
        return {"id": body.get("id"), **body.get("result", {})}


    def export_dataset(self, dataset_id: int) -> bytes:
        import json as _json
        r = self._get("/api/v1/dataset/export/", params={"q": _json.dumps([dataset_id])}, timeout=60)
        r.raise_for_status()
        return r.content

    def export_dashboard(self, dashboard_id: int) -> bytes:
        import json as _json
        r = self._get("/api/v1/dashboard/export/", params={"q": _json.dumps([dashboard_id])}, timeout=60)
        r.raise_for_status()
        return r.content

    def list_dashboards(self, name_pattern: str | None = None) -> list[dict]:
        import fnmatch
        page, page_size, results = 0, 100, []
        while True:
            r = self._get(f"/api/v1/dashboard/?q=(page:{page},page_size:{page_size})")
            r.raise_for_status()
            data = r.json()
            batch = data.get("result", [])
            results.extend(batch)
            if len(results) >= data.get("count", 0) or not batch:
                break
            page += 1
        if name_pattern:
            results = [d for d in results if fnmatch.fnmatch(d.get("dashboard_title", ""), name_pattern)]
        return results

    def export_chart(self, chart_id: int) -> bytes:
        """GET /api/v1/chart/export/?q=[id] → ZIP bytes (includes dataset + database YAMLs)."""
        import json as _json
        r = self._get("/api/v1/chart/export/", params={"q": _json.dumps([chart_id])})
        r.raise_for_status()
        return r.content

    # viz_types where POST /api/v1/chart/data returns "Empty query?" even for healthy charts
    _SKIP_VALIDATE_VIZ = frozenset({"big_number_total", "big_number", "big_number_trend", "table", "pivot_table_v2"})

    def validate_chart(self, chart_id: int) -> str | None:
        """Run a dry-run chart data request; return an error string or None if OK.

        Returns None for chart types that don't support the data endpoint (e.g. big_number).
        """
        import json as _json
        chart = self.get_chart(chart_id)
        datasource_id = chart.get("datasource_id")
        datasource_type = chart.get("datasource_type", "table")
        params = chart.get("params") or "{}"
        if isinstance(params, str):
            params = _json.loads(params)
        if params.get("viz_type") in self._SKIP_VALIDATE_VIZ:
            return None
        # Strip fields that belong at the top level, not inside the query object
        query = {k: v for k, v in params.items() if k not in ("datasource", "datasource_id", "datasource_type")}
        payload = {
            "datasource": {"id": datasource_id, "type": datasource_type},
            "force": False,
            "queries": [query],
            "result_format": "json",
            "result_type": "full",
        }
        r = self._post("/api/v1/chart/data", json=payload)
        if r.status_code == 200:
            body = r.json()
            for q in body.get("result", []):
                if q.get("error"):
                    return q["error"]
                if q.get("status") == "failed":
                    return q.get("message") or "query failed"
            return None
        try:
            body = r.json()
            msg = body.get("message") or str(body)
            return msg
        except Exception:
            return f"HTTP {r.status_code}"

    def import_dashboard_bundle(self, zip_bytes: bytes, overwrite: bool = True) -> None:
        import io, json as _json
        r = self.session.post(
            f"{self.base}/api/v1/dashboard/import/",
            files={"formData": ("bundle.zip", io.BytesIO(zip_bytes), "application/zip")},
            data={"overwrite": _json.dumps(overwrite)},
            headers=self._auth({"Accept": "application/json"}),
            verify=False,
            timeout=120,
        )
        r.raise_for_status()


def _make_superset_client() -> SupersetClient:
    from steve_cli.auth import load_credentials, get_service_url

    creds = load_credentials()
    workspaces = creds.get("workspaces", {})

    ws_id = os.getenv("WORKSPACE_ID")
    if not ws_id:
        if not workspaces:
            raise RuntimeError(
                "Not logged in. Run: steve login"
            )
        if len(workspaces) == 1:
            ws_id = next(iter(workspaces))
        else:
            names = ", ".join(
                f"{e.get('workspace_name', wid)} ({wid})"
                for wid, e in workspaces.items()
            )
            raise RuntimeError(
                f"Multiple workspaces found — set WORKSPACE_ID in your .env or pass --workspace.\n"
                f"Available: {names}"
            )

    entry = workspaces.get(ws_id)
    if not entry:
        raise RuntimeError(
            f"Workspace '{ws_id}' not found in credentials. Run: steve login"
        )
    token = entry.get("token")
    base = get_service_url("superset", ws_id)
    if not token or not base:
        raise RuntimeError(
            f"Incomplete credentials for workspace '{ws_id}'. Run: steve login"
        )
    return SupersetClient(ws_id, token, base)

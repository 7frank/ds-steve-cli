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

    def ensure_chart(self, dataset_id: int, table_name: str) -> dict:
        slice_name = f"{table_name} (table)"
        r = self._get(f"/api/v1/chart/?q=(filters:!((col:datasource_id,opr:eq,value:{dataset_id})))")
        r.raise_for_status()
        for chart in r.json().get("result", []):
            if chart.get("slice_name") == slice_name:
                return chart
        r = self._post(
            "/api/v1/chart/",
            json={
                "datasource_id": dataset_id,
                "datasource_type": "table",
                "viz_type": "table",
                "slice_name": slice_name,
                "params": "{}",
            },
        )
        r.raise_for_status()
        body = r.json()
        return {"id": body.get("id"), **body.get("result", {})}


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

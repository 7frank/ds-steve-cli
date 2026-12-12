from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

_CREDENTIALS_FILE = Path.home() / ".steve" / "credentials.json"


def load_credentials() -> dict:
    if _CREDENTIALS_FILE.exists():
        try:
            return json.loads(_CREDENTIALS_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_credentials(
    workspace_id: str,
    token: str,
    base_url: Optional[str] = None,
    workspace_name: Optional[str] = None,
    expires_at: Optional[str] = None,
    s3_endpoint: Optional[str] = None,
) -> None:
    _CREDENTIALS_FILE.parent.mkdir(parents=True, exist_ok=True)
    creds = load_credentials()
    workspaces = creds.get("workspaces", {})
    entry: dict = {"token": token}
    if base_url:
        entry["base_url"] = base_url.rstrip("/")
    if workspace_name:
        entry["workspace_name"] = workspace_name
    if expires_at:
        entry["expires_at"] = expires_at
    if s3_endpoint:
        entry["s3_endpoint"] = s3_endpoint
    workspaces[workspace_id] = entry
    creds["workspaces"] = workspaces
    _CREDENTIALS_FILE.write_text(json.dumps(creds, indent=2))
    _CREDENTIALS_FILE.chmod(0o600)


def clear_credentials(workspace_id: Optional[str] = None) -> None:
    if workspace_id is None:
        if _CREDENTIALS_FILE.exists():
            _CREDENTIALS_FILE.unlink()
        return
    creds = load_credentials()
    workspaces = creds.get("workspaces", {})
    workspaces.pop(workspace_id, None)
    creds["workspaces"] = workspaces
    _CREDENTIALS_FILE.write_text(json.dumps(creds, indent=2))
    _CREDENTIALS_FILE.chmod(0o600)


def _get_workspace_entry(workspace_id: Optional[str]) -> dict:
    creds = load_credentials()
    workspaces = creds.get("workspaces", {})
    if workspace_id and workspace_id in workspaces:
        return workspaces[workspace_id]
    if workspaces:
        return next(iter(workspaces.values()), {})
    return {}


def _is_token_valid(token: str, stored_expires_at: Optional[str]) -> bool:
    """Check expiry from JWT payload (stp_<header>.<payload>.<sig>) or stored expires_at."""
    if token.startswith("stp_") and token[4:].count(".") >= 2:
        try:
            parts = token[4:].split(".")
            padding = "=" * (-len(parts[1]) % 4)
            payload = json.loads(base64.urlsafe_b64decode(parts[1] + padding))
            return payload.get("exp", 0) > time.time()
        except Exception:
            pass
    if stored_expires_at:
        try:
            return datetime.fromisoformat(stored_expires_at) > datetime.now(timezone.utc)
        except Exception:
            pass
    return True


def _token_ttl_seconds(token: str, stored_expires_at: Optional[str]) -> Optional[float]:
    """Return seconds until expiry, or None if expiry cannot be determined."""
    if token.startswith("stp_") and token[4:].count(".") >= 2:
        try:
            parts = token[4:].split(".")
            padding = "=" * (-len(parts[1]) % 4)
            payload = json.loads(base64.urlsafe_b64decode(parts[1] + padding))
            exp = payload.get("exp")
            if exp:
                return float(exp) - time.time()
        except Exception:
            pass
    if stored_expires_at:
        try:
            delta = datetime.fromisoformat(stored_expires_at) - datetime.now(timezone.utc)
            return delta.total_seconds()
        except Exception:
            pass
    return None


def get_workspaces_needing_login(workspace_names: list[str], min_ttl_seconds: float) -> list[str]:
    """Return subset of workspace_names whose tokens are missing or expire within min_ttl_seconds."""
    creds = load_credentials()
    best: dict[str, float] = {}
    for ws in creds.get("workspaces", {}).values():
        name = ws.get("workspace_name", "")
        if not name:
            continue
        ttl = _token_ttl_seconds(ws.get("token", ""), ws.get("expires_at"))
        if ttl is not None:
            best[name] = max(best.get(name, float("-inf")), ttl)
    return [n for n in workspace_names if best.get(n, float("-inf")) < min_ttl_seconds]


def get_any_valid_token() -> Optional[tuple[str, str]]:
    """Return (token, base_url) for the first non-expired workspace credential."""
    creds = load_credentials()
    for _ws_id, ws in creds.get("workspaces", {}).items():
        token = ws.get("token", "")
        base_url = ws.get("base_url")
        if not base_url:
            continue
        if _is_token_valid(token, ws.get("expires_at")):
            return token, base_url
    return None


def get_token_for_base_url(base_url: str) -> Optional[tuple[str, str]]:
    """Like get_any_valid_token() but only returns tokens whose base_url matches."""
    creds = load_credentials()
    for _ws_id, ws in creds.get("workspaces", {}).items():
        if ws.get("base_url") != base_url:
            continue
        token = ws.get("token", "")
        if _is_token_valid(token, ws.get("expires_at")):
            return token, base_url
    return None


def get_token(workspace_id: Optional[str] = None) -> Optional[str]:
    return _get_workspace_entry(workspace_id).get("token")


def get_s3_endpoint(workspace_id: Optional[str] = None) -> Optional[str]:
    return _get_workspace_entry(workspace_id).get("s3_endpoint")


def get_service_url(service: str, workspace_id: Optional[str] = None) -> Optional[str]:
    import os
    workspace_id = workspace_id or os.environ.get("WORKSPACE_ID")
    entry = _get_workspace_entry(workspace_id)
    base_url = entry.get("base_url")
    if not base_url or not workspace_id:
        return None
    return f"https://{service}-{workspace_id}.{base_url}"

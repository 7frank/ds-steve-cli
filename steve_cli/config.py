from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional

_CONFIG_FILE = Path.home() / ".steve" / "config.json"

BUILTIN_SECTIONS: dict[str, dict[str, str]] = {
    "stage": {
        "dev": "jds-dev.internal.jambit.io",
        "prod": "jds.internal.jambit.io",
    }
}


def load_config() -> dict:
    if _CONFIG_FILE.exists():
        try:
            return json.loads(_CONFIG_FILE.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_config(cfg: dict) -> None:
    _CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    _CONFIG_FILE.write_text(json.dumps(cfg, indent=2))
    _CONFIG_FILE.chmod(0o600)


def get_section(section: str) -> dict[str, tuple[str, str]]:
    """Return {key: (value, source)} where source is 'built-in' or 'config'."""
    builtins = BUILTIN_SECTIONS.get(section, {})
    user = load_config().get(section, {})
    result: dict[str, tuple[str, str]] = {k: (v, "built-in") for k, v in builtins.items()}
    for k, v in user.items():
        result[k] = (v, "config")
    return result


def set_value(section: str, key: str, value: str) -> None:
    cfg = load_config()
    cfg.setdefault(section, {})[key] = value
    save_config(cfg)


def remove_value(section: str, key: str) -> None:
    """Remove a user-defined key. Raises ValueError if it is a built-in."""
    builtins = BUILTIN_SECTIONS.get(section, {})
    if key in builtins:
        raise ValueError(
            f"'{key}' is a built-in {section} value and cannot be removed. "
            f"Override it with: steve config set {section} {key} <new-value>"
        )
    cfg = load_config()
    section_data = cfg.get(section, {})
    if key not in section_data:
        raise KeyError(f"'{key}' not found in [{section}]")
    del section_data[key]
    if not section_data:
        cfg.pop(section, None)
    else:
        cfg[section] = section_data
    save_config(cfg)


def get_value(section: str, key: str) -> Optional[str]:
    return get_section(section).get(key, (None, None))[0]


def get_active_stage() -> Optional[str]:
    """Return the active stage name: STEVE_STAGE env > config defaults.stage > None."""
    env = os.environ.get("STEVE_STAGE")
    if env:
        return env
    return get_value("defaults", "stage")


def get_active_base_url() -> Optional[str]:
    """Return the base_url for the active stage, or None if no stage is configured."""
    stage = get_active_stage()
    if not stage:
        return None
    url = get_value("stage", stage)
    if not url:
        import click
        raise click.ClickException(
            f"Unknown stage '{stage}'. Run 'steve config ls stage' to see available stages."
        )
    return url

"""Konfiguration laden: YAML + Overrides per Umgebungsvariable ORCH_<SEKTION>__<SCHLÜSSEL>."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config" / "orchestrator.yaml"


def _coerce(value: str, current: Any) -> Any:
    if isinstance(current, bool):
        return value.lower() in ("1", "true", "yes", "on")
    if isinstance(current, int):
        return int(value)
    if isinstance(current, float):
        return float(value)
    return value


def _apply_env(cfg: dict[str, Any]) -> None:
    for key, value in os.environ.items():
        if not key.startswith("ORCH_") or "__" not in key:
            continue
        path = key[5:].lower().split("__")
        node = cfg
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = _coerce(value, node.get(path[-1]))


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    path = Path(path or os.environ.get("ORCH_CONFIG", DEFAULT_CONFIG))
    with open(path, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    _apply_env(cfg)
    paths = cfg.setdefault("paths", {})
    for key in ("state_dir", "workspace_root"):
        p = Path(paths.get(key, key))
        paths[key] = str(p if p.is_absolute() else ROOT / p)
    return cfg

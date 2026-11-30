"""Runtime config loaded from a YAML file (mounted from a Kubernetes ConfigMap).

The file is re-read when its mtime changes, which is handy for local runs. In
Kubernetes the Helm chart instead rolls the pods on every config change (checksum
annotation), so a bad config goes through a normal, observable rollout.
"""

from __future__ import annotations

import os
import pathlib
import threading
from typing import Any

import yaml

DEFAULT_PATH = pathlib.Path(__file__).resolve().parents[1] / "config" / "config.yaml"


class ConfigStore:
    def __init__(self, path: pathlib.Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._mtime = -1.0
        self._data: dict[str, Any] = {}

    def get(self) -> dict[str, Any]:
        mtime = self.path.stat().st_mtime
        if mtime != self._mtime:
            with self._lock:
                if mtime != self._mtime:
                    data = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
                    if not isinstance(data, dict):
                        raise ValueError(f"{self.path} must contain a YAML mapping")
                    self._data = data
                    self._mtime = mtime
        return self._data


def config_path_from_env() -> pathlib.Path:
    return pathlib.Path(os.getenv("PAYMENT_CONFIG_PATH", str(DEFAULT_PATH)))

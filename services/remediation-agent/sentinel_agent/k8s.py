"""Thin wrappers around kubectl and helm (the agent runs where both are configured)."""

from __future__ import annotations

import json
import logging
import subprocess
from typing import Any

log = logging.getLogger("sentinel_agent")


class CommandFailed(RuntimeError):
    pass


def run(args: list[str], stdin: str | None = None, timeout: int = 600, check: bool = True) -> str:
    log.debug("run: %s", " ".join(args))
    proc = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise CommandFailed(f"{' '.join(args[:4])}... exited {proc.returncode}: {proc.stderr.strip()[-800:]}")
    return proc.stdout


def kubectl(*args: str, stdin: str | None = None, timeout: int = 600, check: bool = True) -> str:
    return run(["kubectl", *args], stdin=stdin, timeout=timeout, check=check)


def helm(*args: str, timeout: int = 900) -> str:
    return run(["helm", *args], timeout=timeout)


def apply_manifest(manifest: str, namespace: str | None = None) -> None:
    args = ["apply", "-f", "-"]
    if namespace:
        args = ["-n", namespace, *args]
    kubectl(*args, stdin=manifest)


def get_json(*args: str) -> dict[str, Any]:
    return json.loads(kubectl("get", *args, "-o", "json"))

"""Ways to turn an incident into a candidate fix.

- RollbackStrategy: no AI. Reverts allowlisted knobs that drifted from the reviewed
  baseline. Cheap, predictable, and the bar any smarter strategy has to beat.
- GeminiStrategy: an LLM reads the evidence (alerts, metrics, live vs baseline config,
  previous failed attempts) and proposes a patch with a written diagnosis.

Both only *propose*. Guardrails, sandbox verification and promotion are the
orchestrator's job, so a wrong proposal can't reach production.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

from sentinel_agent.context import Incident
from sentinel_agent.guardrails import KNOBS


@dataclass
class Attempt:
    patch: dict[str, int]
    outcome: str  # e.g. "rejected: ...", "sandbox failed: p99 410 ms", "verified"


@dataclass
class Proposal:
    strategy: str
    diagnosis: str
    patch: dict[str, Any]
    confidence: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


class Strategy(Protocol):
    name: str

    def propose(self, incident: Incident, history: list[Attempt]) -> Proposal | None: ...


class RollbackStrategy:
    name = "rollback"

    def propose(self, incident: Incident, history: list[Attempt]) -> Proposal | None:
        if history or not incident.config_drift:
            return None  # one idea only: revert; nothing to revert means nothing to offer
        patch = {key: base for key, (_live, base) in incident.config_drift.items() if base is not None}
        if not patch:
            return None
        changes = ", ".join(f"{k} {live} -> {base}" for k, (live, base) in incident.config_drift.items())
        return Proposal(
            strategy=self.name,
            diagnosis=f"Live config drifted from the reviewed baseline ({changes}); reverting.",
            patch=patch,
            confidence=0.5,
        )


PROMPT = """You are an SRE on call for a payment API on Kubernetes (FastAPI, Postgres ledger via an
asyncpg connection pool, 2+ pods). A burn-rate alert fired. Diagnose the cause from the evidence and
propose ONE config patch that restores the SLOs.

SLOs: availability 99.5% (5xx ratio), latency: 99% of checkouts under 150 ms.
How the ledger works: each checkout holds one pool connection for the duration of its DB write.
Queueing for a connection shows up as ledger_wait_p99_s; the write itself as ledger_write_p99_s.
If no connection is free within ledger.acquire_timeout_ms the request fails with HTTP 503.
Throughput ceiling per pod is roughly pool_size / write_time.

You may ONLY change these knobs (integers, within bounds):
{knobs}

Evidence (signals are Prometheus values; null = no data):
{evidence}

Previous attempts that did NOT fix it (do not repeat them):
{history}

Reply with JSON only:
{{"diagnosis": "<2-4 sentences: what is wrong and why, citing the numbers>",
  "patch": {{"<knob>": <int>, ...}},
  "confidence": <0.0-1.0>}}"""


class GeminiStrategy:
    name = "gemini"

    def __init__(self, model: str | None = None, api_key: str | None = None) -> None:
        self.model = model or os.environ["GEMINI_MODEL"]
        self.api_key = api_key or os.environ["GEMINI_API_KEY"]

    def build_prompt(self, incident: Incident, history: list[Attempt]) -> str:
        knobs = "\n".join(f"- {k}: [{v.minimum}, {v.maximum}] {v.description}" for k, v in KNOBS.items())
        hist = "\n".join(f"- {json.dumps(a.patch)} -> {a.outcome}" for a in history) or "- none"
        return PROMPT.format(knobs=knobs, evidence=json.dumps(incident.to_prompt_dict(), indent=2), history=hist)

    def propose(self, incident: Incident, history: list[Attempt]) -> Proposal | None:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key)
        resp = client.models.generate_content(
            model=self.model,
            contents=self.build_prompt(incident, history),
            config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2),
        )
        data = parse_json_reply(resp.text or "")
        return Proposal(
            strategy=self.name,
            diagnosis=str(data.get("diagnosis", "")),
            patch=data.get("patch") or {},
            confidence=float(data.get("confidence", 0.0)),
            raw=data,
        )


def parse_json_reply(text: str) -> dict[str, Any]:
    """Accepts plain JSON or JSON wrapped in a ```json fence."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("LLM reply is not a JSON object")
    return data


def get_strategy(name: str) -> Strategy:
    if name == "rollback":
        return RollbackStrategy()
    if name == "gemini":
        return GeminiStrategy()
    raise ValueError(f"unknown strategy {name!r}")

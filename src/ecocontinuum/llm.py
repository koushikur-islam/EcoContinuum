"""LLM escalation client and response validation.

The LLM never actuates. It replaces a missing RCA profile: it names the cause
and maps it to CA types the system already supports. Everything downstream --
replica count, CPU configuration, target workers -- is chosen by CP-SAT under
the same constraints as the profile path.

The prompt carries only the intent, the violation evidence, recent metrics for
the affected service and its hosting workers, and the supported CA types.
Keeping it to that is a measured decision, not tidiness: prefill rises from 37
to 96% of call time between a 1.1K and a 30K token prompt (Finding 1), so
prompt size is the single largest lever on escalation cost.
"""
from __future__ import annotations

import dataclasses
import json
import time
import urllib.error
import urllib.request
from typing import Protocol

from .rca import CAType

#: CA type names the validator accepts, matching the supported action set.
_SUPPORTED = {t.value for t in CAType}


@dataclasses.dataclass(frozen=True)
class LLMResponse:
    """A validated diagnosis. Construction does not imply the CAs are feasible."""

    root_cause: str
    evidence: str
    ca_types: tuple[CAType, ...]
    #: Tokens reported by the serving runtime, for the recovery ledger.
    prompt_tokens: int = 0
    output_tokens: int = 0
    latency_seconds: float = 0.0


class InvalidLLMResponse(Exception):
    """The response is missing a required field or names an unsupported CA."""


class TruncatedLLMResponse(InvalidLLMResponse):
    """Generation hit the output-token budget, so the JSON never closed.

    A distinct failure from a well-formed answer that says the wrong thing,
    and it has a different remedy. Conflating the two made a budget that was
    too small look like a model that cannot follow a schema: every escalation
    in one evaluation was rejected, the always-LLM baseline recovered nothing,
    and the gated arm appeared to lose nothing by withholding a model that was
    in fact never given room to answer.
    """


class LLMClient(Protocol):
    """Minimal surface the controller needs. Implemented by Ollama and by stubs."""

    def complete(self, prompt: str) -> tuple[str, dict]:
        """Return the raw completion text and the runtime's own metrics."""


def build_prompt(
    *,
    threshold_seconds: float,
    evidence: str,
    service_metrics: dict,
    worker_metrics: dict,
) -> str:
    """Compose the bounded-context prompt.

    Only the affected service and its hosting workers appear. The continuum is
    deliberately not enumerated.
    """
    return json.dumps(
        {
            "task": (
                "Diagnose the root cause of this response-time intent violation "
                "and choose the corrective action types that address it."
            ),
            "intent_p95_seconds": threshold_seconds,
            "violation_evidence": evidence,
            "service": service_metrics,
            "hosting_workers": worker_metrics,
            "supported_ca_types": sorted(_SUPPORTED),
            "response_schema": {
                "root_cause": "string, at most 12 words",
                "evidence": "string, at most 20 words",
                "ca_types": f"list drawn from {sorted(_SUPPORTED)}",
            },
            "response_rules": [
                "Return one JSON object and nothing else.",
                "Do not restate the input or explain your reasoning.",
            ],
        },
        indent=2,
        sort_keys=True,
    )


def validate(raw: str, metrics: dict | None = None) -> LLMResponse:
    """Parse and check a completion. Rejects rather than repairs.

    A response that omits a field or names an action outside the supported set
    is rejected whole. Repairing it would make the escalation path look more
    capable than it is, and the recovery ledger would no longer describe what
    the model actually produced.
    """
    metrics = metrics or {}
    # Checked before parsing: a truncated answer fails to parse for a reason
    # that has nothing to do with the model's choices.
    if metrics.get("done_reason") == "length":
        raise TruncatedLLMResponse(
            f"generation stopped at the {metrics.get('num_predict', '?')}-token "
            f"budget after {metrics.get('eval_count', '?')} tokens"
        )
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InvalidLLMResponse(f"response is not JSON: {exc}") from None
    if not isinstance(payload, dict):
        raise InvalidLLMResponse("response must be a JSON object")

    for field in ("root_cause", "evidence", "ca_types"):
        if field not in payload:
            raise InvalidLLMResponse(f"response is missing {field!r}")

    root_cause = payload["root_cause"]
    evidence = payload["evidence"]
    if not isinstance(root_cause, str) or not root_cause.strip():
        raise InvalidLLMResponse("root_cause must be a non-empty string")
    if not isinstance(evidence, str) or not evidence.strip():
        raise InvalidLLMResponse("evidence must be a non-empty string")

    names = payload["ca_types"]
    if not isinstance(names, list) or not names:
        raise InvalidLLMResponse("ca_types must be a non-empty list")
    unsupported = [n for n in names if n not in _SUPPORTED]
    if unsupported:
        raise InvalidLLMResponse(f"unsupported CA types: {unsupported}")

    return LLMResponse(
        root_cause=root_cause.strip(),
        evidence=evidence.strip(),
        ca_types=tuple(CAType(n) for n in dict.fromkeys(names)),
        prompt_tokens=int(metrics.get("prompt_eval_count", 0)),
        output_tokens=int(metrics.get("eval_count", 0)),
        latency_seconds=float(metrics.get("client_latency_seconds", 0.0)),
    )


class ScriptedLLM:
    """Replays fixed completions. Used by tests and by no-cluster runs.

    Lets the gate, the solver and the ledger be exercised end to end without a
    GPU, so the artifact runs anywhere.
    """

    def __init__(self, completions: list[str]) -> None:
        self._completions = list(completions)
        self.calls = 0

    def complete(self, prompt: str) -> tuple[str, dict]:
        if not self._completions:
            raise RuntimeError("ScriptedLLM ran out of completions")
        self.calls += 1
        text = self._completions.pop(0)
        return text, {
            "prompt_eval_count": len(prompt) // 4,
            "eval_count": len(text) // 4,
            "client_latency_seconds": 0.0,
        }


class OllamaClient:
    """The real client: Ollama on the controller, Qwen2.5-3B by default.

    Decoding is deterministic -- temperature 0, fixed seed -- so a rerun of
    the same violation produces the same diagnosis, and a difference between
    two techniques is the technique rather than sampling noise.

    `keep_alive` holds the model resident between calls. That costs 3.2-3.4 W
    (Finding 2), which is negligible against the 156 W the controller draws
    standing, and it avoids paying a model load on the recovery path.
    """

    def __init__(
        self,
        model: str = "qwen2.5:3b",
        endpoint: str = "http://127.0.0.1:11434/api/generate",
        keep_alive: str = "30m",
        num_predict: int = 512,
        seed: int = 42,
        timeout_seconds: int = 600,
    ) -> None:
        self.model = model
        self.endpoint = endpoint
        self.keep_alive = keep_alive
        self.num_predict = num_predict
        self.seed = seed
        self.timeout_seconds = timeout_seconds
        self.calls = 0

    def complete(self, prompt: str) -> tuple[str, dict]:
        body = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "keep_alive": self.keep_alive,
            "format": "json",
            "options": {
                "temperature": 0,
                "num_predict": self.num_predict,
                "seed": self.seed,
            },
        }
        request = urllib.request.Request(
            self.endpoint,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        started = time.perf_counter()
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            result = json.loads(response.read().decode("utf-8"))
        latency = time.perf_counter() - started
        self.calls += 1
        # `context` is the KV cache echoed back; it is large and unused here.
        result.pop("context", None)
        metrics = {
            "client_latency_seconds": latency,
            "prompt_eval_count": result.get("prompt_eval_count", 0),
            "eval_count": result.get("eval_count", 0),
            "prompt_eval_duration_seconds": result.get("prompt_eval_duration", 0) / 1e9,
            "eval_duration_seconds": result.get("eval_duration", 0) / 1e9,
            "model": self.model,
            # Ollama reports "stop" when the model finished and "length" when
            # it ran out of budget. Without this a truncated answer is
            # indistinguishable from a malformed one.
            "done_reason": result.get("done_reason", ""),
            "num_predict": self.num_predict,
        }
        return result.get("response", ""), metrics

    def warm(self) -> None:
        """Load the model before a run so the first recovery pays no load."""
        self.complete('Reply with {"root_cause":"warmup","evidence":"warmup",'
                      '"ca_types":["scale_out"]}')
        self.calls -= 1

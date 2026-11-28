"""The escalation gate: deterministic profile first, LLM only when uncovered.

The gate depends on diagnosis coverage alone. It does not consult controller
load, carbon intensity, or any confidence score from the model. That keeps the
rule auditable: for any violation, the reason the LLM was or was not called is
a profile match, which the matcher records.
"""
from __future__ import annotations

import dataclasses
import enum

from . import llm as llm_mod
from .rca import CAType, Match, ViolationState, match_profile


class Mode(str, enum.Enum):
    """How the gate decides whether to call the LLM.

    COVERAGE is EcoContinuum: escalate only when no profile matches.
    ALWAYS is the Always-LLM arm: escalate every violation. It is one flag,
    not a separate controller, so the two arms share the detector, telemetry,
    solver, constraints and ledger, and the only difference is the gate.

    Note what ALWAYS does not reproduce: IntentContinuum also sends the full
    continuum state and lets the model pick the concrete action. Here the
    prompt stays bounded and CP-SAT still chooses the deployment, so this arm
    understates the cost of always escalating. That is the conservative
    direction, and it isolates the gate rather than confounding it with
    context size.
    """

    COVERAGE = "coverage"
    ALWAYS = "always"


class Path(str, enum.Enum):
    """Which reasoning path produced the CA types."""

    PROFILE = "profile"
    LLM = "llm"
    #: The LLM was called and its response was rejected, or it named a cause
    #: outside the compute scope. No CA types are available.
    REJECTED = "rejected"


@dataclasses.dataclass(frozen=True)
class Decision:
    path: Path
    ca_types: tuple[CAType, ...]
    match: Match
    root_cause: str
    #: Present only when the LLM was called, so the ledger can charge its cost.
    llm_response: "llm_mod.LLMResponse | None" = None
    rejection_reason: str = ""
    #: Whether the model was actually asked. REJECTED covers two different
    #: things: a call that was made and whose answer failed, which costs
    #: energy, and a violation that could not be escalated because no client
    #: is configured, which costs nothing. Reading the path alone charged the
    #: second as though it were the first, so a profile-only run was billed
    #: for calls it never made.
    llm_attempted: bool = False
    #: The call hit the output-token budget. Counted apart from a malformed
    #: answer, because the remedy is a bigger budget, not a better model.
    llm_truncated: bool = False

    @property
    def called_llm(self) -> bool:
        return self.llm_attempted


def select_ca_types(
    state: ViolationState,
    client: "llm_mod.LLMClient | None" = None,
    *,
    mode: Mode = Mode.COVERAGE,
    service_metrics: dict | None = None,
    worker_metrics: dict | None = None,
) -> Decision:
    """Return the permitted CA types and the path that produced them."""
    match = match_profile(state)
    if match.covered and mode is Mode.COVERAGE:
        return Decision(
            path=Path.PROFILE,
            ca_types=match.permitted_ca_types,
            match=match,
            root_cause=match.profile.value,
        )

    if client is None:
        if match.covered:
            # ALWAYS mode with no client: fall back to the profile rather than
            # failing a recovery the deterministic path could have handled.
            return Decision(
                path=Path.PROFILE,
                ca_types=match.permitted_ca_types,
                match=match,
                root_cause=match.profile.value,
            )
        return Decision(
            path=Path.REJECTED,
            ca_types=(),
            match=match,
            root_cause="",
            rejection_reason="violation is uncovered and no LLM client is configured",
        )

    prompt = llm_mod.build_prompt(
        threshold_seconds=state.threshold_seconds,
        evidence=match.evidence,
        service_metrics=service_metrics or _default_service_metrics(state),
        worker_metrics=worker_metrics or _default_worker_metrics(state),
    )
    try:
        raw, metrics = client.complete(prompt)
    except Exception as exc:  # noqa: BLE001 - transport, timeout, or runtime
        # The controller runs unattended for the length of an experiment. A
        # model that is unreachable or times out ends this recovery as
        # unresolved and is recorded; it does not take the run down.
        return Decision(
            path=Path.REJECTED,
            ca_types=(),
            match=match,
            root_cause="",
            rejection_reason=f"LLM call failed: {type(exc).__name__}: {exc}",
            llm_attempted=True,
        )
    try:
        response = llm_mod.validate(raw, metrics)
    except llm_mod.TruncatedLLMResponse as exc:
        return Decision(
            path=Path.REJECTED,
            ca_types=(),
            match=match,
            root_cause="",
            llm_response=None,
            rejection_reason=str(exc),
            llm_attempted=True,
            llm_truncated=True,
        )
    except llm_mod.InvalidLLMResponse as exc:
        # The call still happened, so its cost is still charged. The recovery
        # ends unresolved rather than retrying inside the same recovery.
        return Decision(
            path=Path.REJECTED,
            ca_types=(),
            match=match,
            root_cause="",
            llm_response=None,
            rejection_reason=str(exc),
            llm_attempted=True,
        )
    return Decision(
        path=Path.LLM,
        ca_types=response.ca_types,
        match=match,
        root_cause=response.root_cause,
        llm_response=response,
        llm_attempted=True,
    )


def _default_service_metrics(state: ViolationState) -> dict:
    return {
        "service_id": state.service_id,
        "observed_p95_seconds": round(state.observed_p95_seconds, 3),
        "request_rate_per_second": state.request_rate,
        "replica_count": len(state.replicas),
    }


def _default_worker_metrics(state: ViolationState) -> dict:
    hosting = {r.worker for r in state.replicas}
    return {
        w.name: {
            "available": w.available,
            "free_cpu_millicores": w.free_cpu_millicores,
            "free_memory_mib": w.free_memory_mib,
        }
        for w in state.workers
        if w.name in hosting
    }

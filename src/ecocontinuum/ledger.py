"""The recovery ledger.

One recovery emits carbon from three sources, and the whole argument of the
paper is that they have to be added up together: a controller that saves
decision carbon by choosing a worse placement has not saved anything. The
ledger therefore records all three against the same recovery, including the
decision carbon of LLM calls whose response was rejected.

Standing controller power is charged here too. It is the dominant term below
6.2 violations per minute (Finding 2), so a ledger that counted only per-call
inference would miss most of the control plane's cost.
"""
from __future__ import annotations

import dataclasses
import json
import pathlib
from typing import Iterable

JOULES_PER_KWH = 3_600_000.0


def operational_carbon_grams(energy_joules: float, intensity_g_per_kwh: float) -> float:
    """Equation 5: grams of CO2e for an energy quantity at a grid intensity."""
    if energy_joules < 0:
        raise ValueError("energy_joules must be non-negative")
    if intensity_g_per_kwh < 0:
        raise ValueError("intensity_g_per_kwh must be non-negative")
    return energy_joules / JOULES_PER_KWH * intensity_g_per_kwh


@dataclasses.dataclass(frozen=True)
class RecoveryRecord:
    """One recovery, start to outcome."""

    service_id: str
    started_utc: str
    #: "profile", "llm" or "rejected".
    path: str
    root_cause: str
    #: "recovered", "unresolved", "stale" or "no_plan".
    outcome: str
    ca_types: tuple[str, ...]
    decision_carbon_grams: float
    reconfig_carbon_grams: float
    service_carbon_grams: float
    #: Violation to chosen CA: the gate plus the solve. This is the decision
    #: latency the evaluation compares across arms.
    decision_seconds: float
    recovery_seconds: float
    llm_called: bool
    llm_prompt_tokens: int = 0
    llm_output_tokens: int = 0
    solver_status: str = ""
    #: The two parts of `decision_seconds`, kept apart because they are
    #: different costs. The gate is a profile match or an LLM call; the solve
    #: is CP-SAT. Summed alone they hide which one the arm actually pays for.
    gate_seconds: float = 0.0
    solve_seconds: float = 0.0
    #: What a carbon-greedy rule would have chosen for the same violation,
    #: solved over identical constraints so its plan also meets the intent.
    #: Recorded per decision because "a simple rule would have picked the
    #: same thing" is a claim about how often the two agree, which is only
    #: answerable by asking the rule every time.
    llm_truncated: bool = False
    shadow_agrees: bool | None = None
    shadow_carbon_grams: float = 0.0
    #: Carbon of the plan actually chosen, for the ratio against the shadow.
    plan_carbon_grams: float = 0.0
    notes: str = ""

    @property
    def total_carbon_grams(self) -> float:
        return (
            self.decision_carbon_grams
            + self.reconfig_carbon_grams
            + self.service_carbon_grams
        )

    def to_dict(self) -> dict:
        data = dataclasses.asdict(self)
        data["ca_types"] = list(self.ca_types)
        data["total_carbon_grams"] = self.total_carbon_grams
        return data


class RecoveryLedger:
    """Append-only record of every recovery in a run.

    Append-only on purpose: a recovery that failed, was rejected, or found no
    plan costs real controller energy and stays in the accounting. Dropping it
    would make any technique that fails often look cheap.
    """

    def __init__(self, controller_idle_watts: float = 0.0) -> None:
        self.controller_idle_watts = controller_idle_watts
        self._records: list[RecoveryRecord] = []

    def append(self, record: RecoveryRecord) -> None:
        self._records.append(record)

    def __len__(self) -> int:
        return len(self._records)

    def __iter__(self) -> Iterable[RecoveryRecord]:
        return iter(self._records)

    def standing_carbon_grams(
        self, window_seconds: float, intensity_g_per_kwh: float
    ) -> float:
        """Controller carbon for simply being powered on over the window."""
        return operational_carbon_grams(
            self.controller_idle_watts * window_seconds, intensity_g_per_kwh
        )

    def totals(self) -> dict[str, float]:
        return {
            "recoveries": float(len(self._records)),
            "llm_calls": float(sum(r.llm_called for r in self._records)),
            "decision_carbon_grams": sum(r.decision_carbon_grams for r in self._records),
            "reconfig_carbon_grams": sum(r.reconfig_carbon_grams for r in self._records),
            "service_carbon_grams": sum(r.service_carbon_grams for r in self._records),
            "total_carbon_grams": sum(r.total_carbon_grams for r in self._records),
        }

    def write_jsonl(self, path: pathlib.Path | str) -> pathlib.Path:
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for record in self._records:
                handle.write(json.dumps(record.to_dict(), sort_keys=True) + "\n")
        return path

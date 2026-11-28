"""Measured worker profiles: what a replica can serve, and what it costs.

EcoContinuum does not predict response time from a trained model. It measures
one replica of each (worker, CPU configuration) at increasing request rates and
stores the curve. Two quantities are read back from that curve:

* *serving capacity* -- the highest profiled rate whose P95 stays within the
  intent. This is a function of the intent, so it is computed per query rather
  than stored.
* *energy per completed request* -- the coefficient the solver multiplies by
  the routed request rate to get service power.

The solver is linear in these quantities, so the energy coefficient has to be a
single number per (worker, CPU configuration) rather than a curve. We take it
at the serving-capacity rate, which is the operating point the solver is
choosing, and record that choice explicitly in `linearization_rate` so a reader
can see which sample the coefficient came from.

A rate that was never profiled is not extrapolated. Asking for capacity under
an intent that no sample meets returns 0.0, which makes every candidate that
relies on it infeasible, rather than inventing a number.
"""
from __future__ import annotations

import dataclasses
import json
import pathlib
from typing import Iterable, Mapping


@dataclasses.dataclass(frozen=True)
class ProfileSample:
    """One calibration point for a single replica."""

    #: Offered request rate for this sample, requests/s.
    request_rate: float
    #: Measured P95 response time at that rate, seconds.
    p95_seconds: float
    #: Measured energy above worker idle per completed request, joules.
    energy_joules_per_request: float
    #: Fraction of offered requests that completed, 0.0-1.0.
    completion_ratio: float = 1.0

    def __post_init__(self) -> None:
        _require_positive("request_rate", self.request_rate)
        _require_positive("p95_seconds", self.p95_seconds)
        _require_non_negative("energy_joules_per_request", self.energy_joules_per_request)
        if not 0.0 <= self.completion_ratio <= 1.0:
            raise ValueError("completion_ratio must be between 0 and 1")


@dataclasses.dataclass(frozen=True)
class ConfigProfile:
    """The measured curve for one replica of one (worker, CPU configuration)."""

    worker: str
    cpu_config: str
    cpu_request_millicores: float
    memory_request_mib: float
    samples: tuple[ProfileSample, ...]

    def __post_init__(self) -> None:
        _require_positive("cpu_request_millicores", self.cpu_request_millicores)
        _require_positive("memory_request_mib", self.memory_request_mib)
        if not self.samples:
            raise ValueError(f"profile {self.worker}/{self.cpu_config} has no samples")

    def serving_capacity(self, threshold_seconds: float) -> float:
        """Highest profiled rate whose P95 is within the intent.

        Returns 0.0 when no sample meets the intent: the configuration cannot
        be shown to serve anything, so the solver must not rely on it.
        """
        _require_positive("threshold_seconds", threshold_seconds)
        meeting = [
            s.request_rate
            for s in self.samples
            if s.p95_seconds <= threshold_seconds and s.completion_ratio >= 1.0
        ]
        return max(meeting) if meeting else 0.0

    def linearization_rate(self, threshold_seconds: float) -> float:
        """The sample rate the energy coefficient is taken at."""
        capacity = self.serving_capacity(threshold_seconds)
        if capacity > 0.0:
            return capacity
        # No feasible sample: fall back to the slowest profiled rate so the
        # coefficient is still well defined for reporting. Capacity is 0.0, so
        # the solver cannot place load here regardless.
        return min(s.request_rate for s in self.samples)

    def energy_joules_per_request(self, threshold_seconds: float) -> float:
        """Energy coefficient at the operating point the solver would choose."""
        rate = self.linearization_rate(threshold_seconds)
        for sample in self.samples:
            if sample.request_rate == rate:
                return sample.energy_joules_per_request
        raise AssertionError("linearization rate is always one of the samples")


@dataclasses.dataclass(frozen=True)
class WorkerProfile:
    """Static facts about a worker that the solver needs."""

    name: str
    site: str
    #: Electricity Maps zone, used to look up grid carbon intensity.
    zone: str
    #: Measured energy to start one pod on this worker, joules. Charged to
    #: reconfiguration carbon for every pod the chosen CA starts.
    pod_startup_joules: float
    #: Measured idle power, watts. Recorded for the ledger; the solver compares
    #: candidates on energy above idle only, because every node stays powered
    #: on for the whole window regardless of which CA is chosen.
    idle_watts: float

    def __post_init__(self) -> None:
        _require_non_negative("pod_startup_joules", self.pod_startup_joules)
        _require_non_negative("idle_watts", self.idle_watts)


class ProfileStore:
    """Lookup over the measured profiles of one managed service."""

    def __init__(
        self,
        service_id: str,
        workers: Iterable[WorkerProfile],
        configs: Iterable[ConfigProfile],
        provenance: str = "",
    ) -> None:
        self.service_id = service_id
        self.provenance = provenance
        self._workers: dict[str, WorkerProfile] = {w.name: w for w in workers}
        self._configs: dict[tuple[str, str], ConfigProfile] = {
            (c.worker, c.cpu_config): c for c in configs
        }
        unknown = {c.worker for c in self._configs.values()} - set(self._workers)
        if unknown:
            raise ValueError(f"profiles reference unknown workers: {sorted(unknown)}")

    # -- workers ---------------------------------------------------------
    def worker(self, name: str) -> WorkerProfile:
        try:
            return self._workers[name]
        except KeyError:
            raise KeyError(f"no profile for worker {name!r}") from None

    def worker_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._workers))

    # -- configurations --------------------------------------------------
    def config(self, worker: str, cpu_config: str) -> ConfigProfile:
        try:
            return self._configs[(worker, cpu_config)]
        except KeyError:
            raise KeyError(f"no profile for {worker!r}/{cpu_config!r}") from None

    def has(self, worker: str, cpu_config: str) -> bool:
        return (worker, cpu_config) in self._configs

    def cpu_configs(self, worker: str) -> tuple[str, ...]:
        return tuple(sorted(c for w, c in self._configs if w == worker))

    def pairs(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(self._configs))

    def serving_capacity_map(self, threshold_seconds: float) -> dict[tuple[str, str], float]:
        """Per-replica capacity for every profiled pair, for the RCA matcher."""
        return {
            key: profile.serving_capacity(threshold_seconds)
            for key, profile in self._configs.items()
        }

    # -- loading ---------------------------------------------------------
    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> "ProfileStore":
        if not isinstance(payload, Mapping):
            raise ValueError("profile payload must be a JSON object")
        service_id = _require_str(payload, "service_id")
        workers = [
            WorkerProfile(
                name=_require_str(entry, "name"),
                site=_require_str(entry, "site"),
                zone=_require_str(entry, "zone"),
                pod_startup_joules=_require_number(entry, "pod_startup_joules"),
                idle_watts=_require_number(entry, "idle_watts"),
            )
            for entry in _require_list(payload, "workers")
        ]
        configs = [
            ConfigProfile(
                worker=_require_str(entry, "worker"),
                cpu_config=_require_str(entry, "cpu_config"),
                cpu_request_millicores=_require_number(entry, "cpu_request_millicores"),
                memory_request_mib=_require_number(entry, "memory_request_mib"),
                samples=tuple(
                    ProfileSample(
                        request_rate=_require_number(s, "request_rate"),
                        p95_seconds=_require_number(s, "p95_seconds"),
                        energy_joules_per_request=_require_number(
                            s, "energy_joules_per_request"
                        ),
                        completion_ratio=float(s.get("completion_ratio", 1.0)),
                    )
                    for s in _require_list(entry, "samples")
                ),
            )
            for entry in _require_list(payload, "configs")
        ]
        return cls(
            service_id=service_id,
            workers=workers,
            configs=configs,
            provenance=str(payload.get("provenance", "")),
        )

    @classmethod
    def load(cls, path: pathlib.Path | str) -> "ProfileStore":
        path = pathlib.Path(path)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read profile file {path}") from exc
        return cls.from_dict(payload)


# -- small validators, kept local so the loader errors name the bad field ----
def _require_non_negative(name: str, value: float) -> None:
    if value < 0:
        raise ValueError(f"{name} must be non-negative, got {value}")


def _require_positive(name: str, value: float) -> None:
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")


def _require_str(obj: Mapping[str, object], key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"field {key!r} must be a non-empty string")
    return value


def _require_number(obj: Mapping[str, object], key: str) -> float:
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"field {key!r} must be a number")
    return float(value)


def _require_list(obj: Mapping[str, object], key: str) -> list:
    value = obj.get(key)
    if not isinstance(value, list) or not value:
        raise ValueError(f"field {key!r} must be a non-empty list")
    return value

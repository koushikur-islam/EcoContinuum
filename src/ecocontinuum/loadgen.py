"""Open-loop load generator with a ramping offered rate.

The intent is a response time the client observes, so latency is measured at
the client and the Prometheus histogram the detector reads is exported from
here. Nothing in the service has to be instrumented for the controller to see
what its users see.

Open loop, not closed loop: request departures follow a schedule and do not
wait for earlier replies. A closed-loop generator throttles itself when the
service slows down, which hides exactly the overload the experiment is trying
to create -- offered load would silently fall to whatever the service could
serve, and the violation would never appear.

The rate ramps on a schedule because the result that matters is a curve, not
a point. Finding 2 puts the crossover at 6.2 violations per minute and serial
controller saturation at 6.7, so a run has to cross that region rather than
sit on one side of it.
"""
from __future__ import annotations

import dataclasses
import random
import threading
import time
from typing import Callable, Iterator

#: Histogram buckets in seconds. Dense around the sub-second intents these
#: services are given, so the P95 estimate near the threshold is not dominated
#: by bucket width.
DEFAULT_BUCKETS = (
    0.05, 0.1, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 5.0, 7.5, 10.0, 20.0, 30.0
)


@dataclasses.dataclass(frozen=True)
class RampStage:
    """One step of the offered-rate schedule."""

    rate_per_second: float
    duration_seconds: float

    def __post_init__(self) -> None:
        if self.rate_per_second <= 0:
            raise ValueError("rate_per_second must be positive")
        if self.duration_seconds <= 0:
            raise ValueError("duration_seconds must be positive")


def linear_ramp(
    start: float, stop: float, steps: int, seconds_per_step: float
) -> tuple[RampStage, ...]:
    """Evenly spaced stages from `start` to `stop`, inclusive."""
    if steps < 1:
        raise ValueError("steps must be at least 1")
    if steps == 1:
        return (RampStage(start, seconds_per_step),)
    span = (stop - start) / (steps - 1)
    return tuple(
        RampStage(start + span * i, seconds_per_step) for i in range(steps)
    )


class Histogram:
    """Cumulative histogram in Prometheus text-exposition form."""

    def __init__(self, buckets: tuple[float, ...] = DEFAULT_BUCKETS) -> None:
        self.buckets = tuple(sorted(buckets))
        self._counts = [0] * len(self.buckets)
        self._inf = 0
        self._sum = 0.0
        self._lock = threading.Lock()

    def observe(self, value: float) -> None:
        with self._lock:
            self._sum += value
            self._inf += 1
            for index, edge in enumerate(self.buckets):
                if value <= edge:
                    self._counts[index] += 1

    def snapshot(self) -> tuple[list[tuple[float, int]], float, int]:
        with self._lock:
            return list(zip(self.buckets, self._counts)), self._sum, self._inf


@dataclasses.dataclass
class Metrics:
    """The two series the detector queries, plus failure counts."""

    service: str
    histogram: Histogram = dataclasses.field(default_factory=Histogram)
    requests_total: int = 0
    failures_total: int = 0
    offered_total: int = 0
    _lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)

    def record(self, latency_seconds: float, ok: bool) -> None:
        with self._lock:
            self.offered_total += 1
            if ok:
                self.requests_total += 1
            else:
                self.failures_total += 1
        # A failed request has no meaningful response time, so it is counted
        # but never folded into the latency distribution. Including timeouts
        # as very slow successes would make a dropping service look merely
        # slow, which is the confusion Finding 3 warns about.
        if ok:
            self.histogram.observe(latency_seconds)

    def render(self) -> str:
        buckets, total_seconds, count = self.histogram.snapshot()
        label = f'service="{self.service}"'
        lines = [
            "# HELP ecocontinuum_request_duration_seconds Client-observed response time.",
            "# TYPE ecocontinuum_request_duration_seconds histogram",
        ]
        for edge, value in buckets:
            lines.append(
                f'ecocontinuum_request_duration_seconds_bucket{{{label},le="{edge}"}} {value}'
            )
        lines += [
            f'ecocontinuum_request_duration_seconds_bucket{{{label},le="+Inf"}} {count}',
            f"ecocontinuum_request_duration_seconds_sum{{{label}}} {total_seconds}",
            f"ecocontinuum_request_duration_seconds_count{{{label}}} {count}",
            "# HELP ecocontinuum_requests_total Successfully completed requests.",
            "# TYPE ecocontinuum_requests_total counter",
            f"ecocontinuum_requests_total{{{label}}} {self.requests_total}",
            "# HELP ecocontinuum_request_failures_total Requests that errored or timed out.",
            "# TYPE ecocontinuum_request_failures_total counter",
            f"ecocontinuum_request_failures_total{{{label}}} {self.failures_total}",
            "# HELP ecocontinuum_requests_offered_total Requests the generator attempted.",
            "# TYPE ecocontinuum_requests_offered_total counter",
            f"ecocontinuum_requests_offered_total{{{label}}} {self.offered_total}",
        ]
        return "\n".join(lines) + "\n"


def poisson_departures(
    stages: tuple[RampStage, ...], seed: int = 42
) -> Iterator[tuple[float, float]]:
    """Yield (departure_offset_seconds, offered_rate) for the whole schedule.

    Exponential inter-arrivals within each stage, so the process is Poisson at
    that stage's rate. The schedule is generated from a seed and is therefore
    identical across arms: two techniques see the same arrivals, and a
    difference between them is the technique.
    """
    rng = random.Random(seed)
    now = 0.0
    for stage in stages:
        stage_end = now + stage.duration_seconds
        while now < stage_end:
            now += rng.expovariate(stage.rate_per_second)
            if now < stage_end:
                yield now, stage.rate_per_second


class LoadGenerator:
    """Drives requests on an open-loop schedule and records every one."""

    def __init__(
        self,
        send: Callable[[], tuple[float, bool]],
        stages: tuple[RampStage, ...],
        metrics: Metrics,
        on_result: Callable[[dict], None] | None = None,
        seed: int = 42,
        max_in_flight: int = 256,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.send = send
        self.stages = stages
        self.metrics = metrics
        self.on_result = on_result
        self.seed = seed
        self.max_in_flight = max_in_flight
        self._clock = clock
        self._stop = threading.Event()
        self._in_flight = threading.Semaphore(max_in_flight)
        self.shed = 0

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> dict:
        """Send the whole schedule. Returns a summary."""
        started = self._clock()
        threads: list[threading.Thread] = []
        for offset, rate in poisson_departures(self.stages, self.seed):
            if self._stop.is_set():
                break
            delay = started + offset - self._clock()
            if delay > 0:
                self._stop.wait(delay)
            if self._stop.is_set():
                break
            if not self._in_flight.acquire(blocking=False):
                # The generator is at its concurrency ceiling. The request is
                # recorded as shed rather than delayed, because delaying it
                # would quietly convert open-loop offered load into closed
                # loop and hide the overload.
                self.shed += 1
                self.metrics.record(0.0, ok=False)
                continue
            thread = threading.Thread(
                target=self._one, args=(offset, rate), daemon=True
            )
            thread.start()
            threads.append(thread)
            threads = [t for t in threads if t.is_alive()]

        for thread in threads:
            thread.join(timeout=30.0)
        elapsed = self._clock() - started
        return {
            "elapsed_seconds": elapsed,
            "offered": self.metrics.offered_total,
            "completed": self.metrics.requests_total,
            "failed": self.metrics.failures_total,
            "shed_at_concurrency_limit": self.shed,
            "stages": [dataclasses.asdict(s) for s in self.stages],
            "seed": self.seed,
        }

    def _one(self, offset: float, rate: float) -> None:
        try:
            latency, ok = self.send()
        except Exception:  # noqa: BLE001 - a transport failure is a failed request
            latency, ok = 0.0, False
        finally:
            self._in_flight.release()
        self.metrics.record(latency, ok)
        if self.on_result is not None:
            self.on_result(
                {
                    "scheduled_offset_seconds": offset,
                    "offered_rate": rate,
                    "latency_seconds": latency,
                    "ok": ok,
                }
            )

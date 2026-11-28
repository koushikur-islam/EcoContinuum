"""Generate reproducible synthetic arrival traces for controller experiments.

These traces contain arrival times and logical service identifiers only. They
are inputs to an experiment, not measured workloads or performance results.
"""

from __future__ import annotations

import math
import random
from dataclasses import asdict, dataclass
from typing import Iterator, Literal


Pattern = Literal["poisson", "bursty", "gaussian"]


@dataclass(frozen=True)
class ArrivalConfig:
    """A synthetic arrival process with a specified average arrival rate.

    The burst and Gaussian patterns are nonhomogeneous Poisson processes. Their
    time-varying rates are normalized to the same expected average rate as the
    constant-rate Poisson pattern over the selected duration.
    """

    pattern: Pattern
    duration_seconds: float
    mean_rate_per_second: float
    service_count: int
    seed: int
    peak_multiplier: float = 4.0
    burst_period_seconds: float = 60.0
    burst_width_seconds: float = 10.0
    gaussian_sigma_fraction: float = 1.0 / 6.0

    def __post_init__(self) -> None:
        if self.pattern not in {"poisson", "bursty", "gaussian"}:
            raise ValueError("pattern must be poisson, bursty, or gaussian")
        for name in (
            "duration_seconds",
            "mean_rate_per_second",
            "burst_period_seconds",
            "burst_width_seconds",
            "gaussian_sigma_fraction",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if not math.isfinite(self.peak_multiplier) or self.peak_multiplier < 1:
            raise ValueError("peak_multiplier must be finite and at least 1")
        if self.burst_width_seconds > self.burst_period_seconds:
            raise ValueError("burst_width_seconds cannot exceed burst_period_seconds")
        if isinstance(self.service_count, bool) or not isinstance(self.service_count, int) or self.service_count < 1:
            raise ValueError("service_count must be a positive integer")
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise ValueError("seed must be an integer")

    def shape_integral_seconds(self) -> float:
        """Integrate the unnormalized rate shape over the trace duration."""
        duration = self.duration_seconds
        if self.pattern == "poisson":
            return duration
        if self.pattern == "bursty":
            periods = math.floor(duration / self.burst_period_seconds)
            remainder = duration - periods * self.burst_period_seconds
            burst_time = periods * self.burst_width_seconds + min(remainder, self.burst_width_seconds)
            return duration + (self.peak_multiplier - 1.0) * burst_time

        sigma = duration * self.gaussian_sigma_fraction
        center = duration / 2.0
        scale = math.sqrt(2.0) * sigma
        gaussian_area = sigma * math.sqrt(math.pi / 2.0) * (
            math.erf((duration - center) / scale) - math.erf(-center / scale)
        )
        return duration + (self.peak_multiplier - 1.0) * gaussian_area

    def rate_at(self, offset_seconds: float) -> float:
        """Return the arrival rate at an offset within the experiment."""
        if not math.isfinite(offset_seconds) or not 0 <= offset_seconds <= self.duration_seconds:
            raise ValueError("offset_seconds must lie within the trace duration")
        base_rate = self.mean_rate_per_second * self.duration_seconds / self.shape_integral_seconds()
        if self.pattern == "poisson":
            return base_rate
        if self.pattern == "bursty":
            in_burst = offset_seconds % self.burst_period_seconds < self.burst_width_seconds
            return base_rate * (self.peak_multiplier if in_burst else 1.0)
        sigma = self.duration_seconds * self.gaussian_sigma_fraction
        distance = (offset_seconds - self.duration_seconds / 2.0) / sigma
        return base_rate * (1.0 + (self.peak_multiplier - 1.0) * math.exp(-0.5 * distance * distance))

    def peak_rate_per_second(self) -> float:
        """Return a valid maximum rate for thinning candidate arrivals."""
        base_rate = self.mean_rate_per_second * self.duration_seconds / self.shape_integral_seconds()
        return base_rate if self.pattern == "poisson" else base_rate * self.peak_multiplier

    def metadata(self) -> dict[str, object]:
        return {
            "type": "metadata",
            "schema_version": 1,
            "trace_source": "synthetic",
            "arrival_process": (
                "homogeneous_poisson" if self.pattern == "poisson" else "nonhomogeneous_poisson"
            ),
            **asdict(self),
            "expected_arrival_count": self.mean_rate_per_second * self.duration_seconds,
            "maximum_rate_per_second": self.peak_rate_per_second(),
        }


def generate_arrivals(config: ArrivalConfig) -> Iterator[dict[str, object]]:
    """Yield a seeded arrival stream using nonhomogeneous Poisson thinning."""
    rng = random.Random(config.seed)
    peak_rate = config.peak_rate_per_second()
    offset = 0.0
    request_number = 0

    while True:
        offset += rng.expovariate(peak_rate)
        if offset >= config.duration_seconds:
            return
        if config.pattern != "poisson" and rng.random() >= config.rate_at(offset) / peak_rate:
            continue
        request_number += 1
        yield {
            "type": "arrival",
            "request_id": f"request-{request_number:08d}",
            "service_id": f"service-{rng.randrange(config.service_count) + 1:04d}",
            "offset_seconds": offset,
        }

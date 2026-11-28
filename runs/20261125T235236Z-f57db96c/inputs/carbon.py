"""Unit-safe energy and operational-carbon accounting primitives."""

from __future__ import annotations

from dataclasses import dataclass


JOULES_PER_KILOWATT_HOUR = 3_600_000.0


def joules_to_kilowatt_hours(joules: float) -> float:
    """Convert energy in joules to kilowatt-hours."""
    _require_non_negative("joules", joules)
    return joules / JOULES_PER_KILOWATT_HOUR


def idle_energy_joules(*, idle_power_watts: float, duration_seconds: float) -> float:
    """Return the baseline energy for an observation window."""
    _require_non_negative("idle_power_watts", idle_power_watts)
    _require_non_negative("duration_seconds", duration_seconds)
    return idle_power_watts * duration_seconds


def idle_subtracted_energy_joules(
    *,
    observed_energy_joules: float,
    idle_power_watts: float,
    duration_seconds: float,
) -> float:
    """Return the non-negative dynamic energy for a measured window.

    IPMI and RAPL may measure the whole host rather than one container.  The
    caller records both values; this helper returns only the explicit
    idle-subtracted quantity used for operational-carbon accounting.
    """
    _require_non_negative("observed_energy_joules", observed_energy_joules)
    baseline = idle_energy_joules(
        idle_power_watts=idle_power_watts,
        duration_seconds=duration_seconds,
    )
    return max(0.0, observed_energy_joules - baseline)


def operational_carbon_grams(
    *,
    energy_joules: float,
    carbon_intensity_g_per_kwh: float,
) -> float:
    """Calculate operational carbon in grams of CO2e."""
    _require_non_negative("energy_joules", energy_joules)
    _require_non_negative("carbon_intensity_g_per_kwh", carbon_intensity_g_per_kwh)
    return joules_to_kilowatt_hours(energy_joules) * carbon_intensity_g_per_kwh


@dataclass(frozen=True)
class EnergyWindow:
    """A host-energy observation with transparent idle subtraction."""

    observed_energy_joules: float
    duration_seconds: float
    idle_power_watts: float

    def __post_init__(self) -> None:
        _require_non_negative("observed_energy_joules", self.observed_energy_joules)
        _require_non_negative("duration_seconds", self.duration_seconds)
        _require_non_negative("idle_power_watts", self.idle_power_watts)

    @property
    def idle_energy_joules(self) -> float:
        return idle_energy_joules(
            idle_power_watts=self.idle_power_watts,
            duration_seconds=self.duration_seconds,
        )

    @property
    def dynamic_energy_joules(self) -> float:
        return idle_subtracted_energy_joules(
            observed_energy_joules=self.observed_energy_joules,
            idle_power_watts=self.idle_power_watts,
            duration_seconds=self.duration_seconds,
        )

    def operational_carbon_grams(self, carbon_intensity_g_per_kwh: float) -> float:
        """Calculate carbon from this window's idle-subtracted energy."""
        return operational_carbon_grams(
            energy_joules=self.dynamic_energy_joules,
            carbon_intensity_g_per_kwh=carbon_intensity_g_per_kwh,
        )


def _require_non_negative(name: str, value: float) -> None:
    if value < 0:
        raise ValueError(f"{name} must be non-negative")

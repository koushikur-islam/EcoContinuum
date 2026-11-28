from __future__ import annotations

import unittest

from ecocontinuum.carbon import (
    EnergyWindow,
    idle_subtracted_energy_joules,
    joules_to_kilowatt_hours,
    operational_carbon_grams,
)


class CarbonAccountingTests(unittest.TestCase):
    def test_joules_convert_to_kilowatt_hours(self) -> None:
        self.assertEqual(joules_to_kilowatt_hours(3_600_000), 1.0)

    def test_idle_subtraction_retains_only_dynamic_energy(self) -> None:
        dynamic = idle_subtracted_energy_joules(
            observed_energy_joules=1_000,
            idle_power_watts=10,
            duration_seconds=60,
        )
        self.assertEqual(dynamic, 400)

    def test_idle_subtraction_never_reports_negative_energy(self) -> None:
        dynamic = idle_subtracted_energy_joules(
            observed_energy_joules=100,
            idle_power_watts=10,
            duration_seconds=60,
        )
        self.assertEqual(dynamic, 0)

    def test_operational_carbon_uses_time_aligned_intensity(self) -> None:
        carbon = operational_carbon_grams(
            energy_joules=3_600_000,
            carbon_intensity_g_per_kwh=400,
        )
        self.assertEqual(carbon, 400)

    def test_energy_window_exposes_all_accounting_values(self) -> None:
        window = EnergyWindow(
            observed_energy_joules=1_000,
            duration_seconds=60,
            idle_power_watts=10,
        )

        self.assertEqual(window.idle_energy_joules, 600)
        self.assertEqual(window.dynamic_energy_joules, 400)
        self.assertAlmostEqual(window.operational_carbon_grams(400), 400 / 9_000)

    def test_negative_inputs_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            operational_carbon_grams(
                energy_joules=-1,
                carbon_intensity_g_per_kwh=400,
            )


if __name__ == "__main__":
    unittest.main()

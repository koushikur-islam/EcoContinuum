from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("profile_worker", ROOT / "scripts" / "profile_ffmpeg_worker.py")
profile_worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile_worker)
summary_spec = importlib.util.spec_from_file_location("profile_summary", ROOT / "scripts" / "summarize_worker_profiles.py")
profile_summary = importlib.util.module_from_spec(summary_spec)
summary_spec.loader.exec_module(profile_summary)
carbon_spec = importlib.util.spec_from_file_location("profile_carbon", ROOT / "scripts" / "estimate_profile_carbon.py")
profile_carbon = importlib.util.module_from_spec(carbon_spec)
carbon_spec.loader.exec_module(profile_carbon)
carbon_summary_spec = importlib.util.spec_from_file_location("carbon_summary", ROOT / "scripts" / "summarize_profile_carbon.py")
carbon_summary = importlib.util.module_from_spec(carbon_summary_spec)
carbon_summary_spec.loader.exec_module(carbon_summary)


class WorkerProfileTests(unittest.TestCase):
    def test_reads_aggregated_perf_package_and_dram_energy(self) -> None:
        output = "35.76;Joules;power/energy-pkg/;2004166751;100.00;;\n2.27;Joules;power/energy-ram/;2004159921;100.00;;\n"
        self.assertEqual(profile_worker.parse_perf_csv(output), {"cpu_package_joules": 35.76, "dram_joules": 2.27})

    def test_unavailable_event_is_not_treated_as_zero(self) -> None:
        output = "35.76;Joules;power/energy-pkg/;1;100.00;;\n<not supported>;Joules;power/energy-ram/;0;0.00;;\n"
        with self.assertRaisesRegex(ValueError, "Unavailable"):
            profile_worker.parse_perf_csv(output)

    def test_missing_or_duplicated_event_fails(self) -> None:
        package = "35.76;Joules;power/energy-pkg/;1;100.00;;\n"
        with self.assertRaisesRegex(ValueError, "missing"):
            profile_worker.parse_perf_csv(package)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            profile_worker.parse_perf_csv(package + package)

    def test_summary_keeps_failures_and_separates_energy_domains(self) -> None:
        records = [
            {"worker_alias": "worker", "status": "completed", "elapsed_seconds": 2,
             "energy": {"cpu_package_joules": 20, "dram_joules": 5}},
            {"worker_alias": "worker", "status": "completed", "elapsed_seconds": 4,
             "energy": {"cpu_package_joules": 30, "dram_joules": 7}},
            {"worker_alias": "worker", "status": "failed"},
        ]
        result = profile_summary.summarize(records)[0]
        self.assertEqual((result["attempts"], result["completed"], result["failed"]), (3, 2, 1))
        self.assertEqual(result["mean_elapsed_seconds"], 3)
        self.assertEqual(result["mean_cpu_package_joules"], 25)
        self.assertEqual(result["mean_dram_joules"], 6)
        self.assertEqual(result["mean_cpu_plus_dram_joules"], 31)

    def test_carbon_requires_full_grid_interval_coverage(self) -> None:
        profile = {"worker_alias": "worker", "status": "completed", "repetition": 1,
                   "started_at_utc": "2026-11-25T23:52:00+00:00", "finished_at_utc": "2026-11-25T23:53:00+00:00",
                   "energy": {"cpu_package_joules": 3600000, "dram_joules": 0}}
        observation = {"site": "tacc", "zone": "A", "emission_factor_type": "direct", "flow_traced": True,
                       "temporal_granularity": "5_minutes", "observed_at": "2026-11-25T23:50:00+00:00",
                       "retrieved_at": "2026-11-25T23:52:59+00:00", "intensity_gco2e_per_kwh": 300}
        estimate = profile_carbon.estimate_trial(profile, [observation], "tacc", "A")
        self.assertEqual(estimate["estimated_cpu_and_dram_carbon_gco2e"], 300)
        profile["finished_at_utc"] = "2026-11-25T23:55:01+00:00"
        self.assertEqual(profile_carbon.estimate_trial(profile, [observation], "tacc", "A")["status"], "unavailable")
        self.assertEqual(profile_carbon.estimate_trial(profile, [observation], "uc", "B")["status"], "unavailable")

    def test_carbon_summary_reports_missing_estimates(self) -> None:
        rows = [{"worker": "worker", "status": "estimated", "estimated_cpu_and_dram_carbon_gco2e": 0.1},
                {"worker": "worker", "status": "unavailable"}]
        result = carbon_summary.summarize(rows)[0]
        self.assertEqual((result["attempts"], result["estimated"], result["unavailable"]), (2, 1, 1))
        self.assertEqual(result["mean_carbon_gco2e"], 0.1)


if __name__ == "__main__":
    unittest.main()

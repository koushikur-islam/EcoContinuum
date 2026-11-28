from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from ecocontinuum.arrivals import ArrivalConfig, generate_arrivals


ROOT = Path(__file__).resolve().parents[1]


class ArrivalTraceTests(unittest.TestCase):
    def config(self, pattern: str, **overrides: object) -> ArrivalConfig:
        values: dict[str, object] = {
            "pattern": pattern,
            "duration_seconds": 300.0,
            "mean_rate_per_second": 5.0,
            "service_count": 4,
            "seed": 19,
        }
        values.update(overrides)
        return ArrivalConfig(**values)

    def test_seeded_trace_has_valid_order_and_service_ids(self) -> None:
        for pattern in ("poisson", "bursty", "gaussian"):
            with self.subTest(pattern=pattern):
                config = self.config(pattern)
                arrivals = list(generate_arrivals(config))
                self.assertEqual(arrivals, list(generate_arrivals(config)))
                offsets = [event["offset_seconds"] for event in arrivals]
                self.assertEqual(offsets, sorted(offsets))
                self.assertTrue(all(0 <= time < config.duration_seconds for time in offsets))
                self.assertEqual(len({event["request_id"] for event in arrivals}), len(arrivals))
                self.assertTrue({event["service_id"] for event in arrivals}.issubset(
                    {"service-0001", "service-0002", "service-0003", "service-0004"}
                ))

    def test_patterns_have_comparable_mean_rates_and_distinct_shapes(self) -> None:
        traces = {
            pattern: list(generate_arrivals(self.config(pattern)))
            for pattern in ("poisson", "bursty", "gaussian")
        }
        for arrivals in traces.values():
            self.assertGreater(len(arrivals), 1_300)
            self.assertLess(len(arrivals), 1_700)

        burst = traces["bursty"]
        in_burst = sum(event["offset_seconds"] % 60 < 10 for event in burst)
        self.assertGreater(in_burst / len(burst), 0.35)
        gaussian = traces["gaussian"]
        middle = sum(125 <= event["offset_seconds"] < 175 for event in gaussian)
        edge = sum(event["offset_seconds"] < 50 for event in gaussian)
        self.assertGreater(middle, edge * 1.5)

    def test_invalid_parameters_are_rejected(self) -> None:
        for overrides in (
            {"duration_seconds": 0},
            {"mean_rate_per_second": float("nan")},
            {"service_count": 0},
            {"peak_multiplier": 0.5},
            {"burst_width_seconds": 61},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.config("bursty", **overrides)

    def test_cli_labels_synthetic_data_and_does_not_overwrite_trace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "arrivals.jsonl"
            command = [
                sys.executable, str(ROOT / "scripts/generate_arrivals.py"),
                "--pattern", "poisson", "--duration-seconds", "30",
                "--mean-rate", "1", "--services", "2", "--seed", "7",
                "--output", str(output),
            ]
            subprocess.run(command, check=True, capture_output=True, text=True)
            original = output.read_text(encoding="utf-8")
            records = [json.loads(line) for line in original.splitlines()]
            self.assertEqual(records[0]["trace_source"], "synthetic")
            self.assertEqual(records[0]["arrival_process"], "homogeneous_poisson")
            self.assertGreater(len(records), 1)
            second = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual(output.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()

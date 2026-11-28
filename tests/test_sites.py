from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ecocontinuum.electricitymaps import CarbonDataError
from ecocontinuum.sites import load_sites


ROOT = Path(__file__).resolve().parents[1]


class SiteMappingTests(unittest.TestCase):
    def test_deployment_maps_each_node_to_one_active_site(self) -> None:
        sites = load_sites(ROOT / "config" / "site-mapping.json")
        nodes = {node: site.id for site in sites for node in site.nodes}
        self.assertEqual(nodes["eco-tacc-controller"], "tacc")
        self.assertEqual(nodes["eco-worker-uc-2"], "uc")
        self.assertEqual(nodes["eco-worker-ncar"], "ncar")
        self.assertEqual(len(nodes), 6)
        self.assertEqual(next(site for site in sites if site.id == "ncar").status, "active")
        self.assertEqual(next(site for site in sites if site.id == "uc").zone, "US-MIDA-PJM")

    def test_duplicate_node_mapping_is_rejected(self) -> None:
        config = {"sites": [
            {"id": "a", "zone": "A", "status": "active", "nodes": ["worker"]},
            {"id": "b", "zone": "B", "status": "active", "nodes": ["worker"]},
        ]}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "sites.json"
            path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "more than once"):
                load_sites(path)

    def test_multi_site_collector_preserves_success_and_reports_failure(self) -> None:
        spec = importlib.util.spec_from_file_location("site_collector", ROOT / "scripts" / "collect_site_intensities.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        record = {"site": "tacc", "zone": "US-TEX-ERCO", "intensity_gco2e_per_kwh": 300.0}
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "observations.jsonl"
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.dict(os.environ, {"ELECTRICITY_MAPS_API_KEY": "test-key"}), \
                 patch.object(sys, "argv", ["collect_site_intensities.py", "--output", str(output)]), \
                 patch.object(module, "fetch_latest", side_effect=[SimpleNamespace(as_dict=lambda: record), CarbonDataError("HTTP 403"), CarbonDataError("HTTP 403")]) as fetch, \
                 contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = module.main()
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(output.read_text()), record)
            self.assertIn("Site uc: HTTP 403", stderr.getvalue())
            self.assertEqual([call.kwargs["site"] for call in fetch.call_args_list], ["tacc", "uc", "ncar"])
            self.assertNotIn("test-key", stdout.getvalue() + stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import io
import json
import os
import socket
import ssl
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from unittest.mock import patch

from ecocontinuum.electricitymaps import CarbonDataError, _https_context, fetch_latest, parse_observation


NOW = datetime(2026, 11, 25, 20, 0, tzinfo=timezone.utc)


def payload(value: object = 350.0) -> dict[str, object]:
    return {
        "zone": "US-TEX-ERCO",
        "unit": "gCO₂eq/kWh",
        "temporalGranularity": "hourly",
        "emissionFactorType": "direct",
        "flowTraced": True,
        "data": {
            "value": value,
            "datetime": "2026-11-25T19:00:00Z",
            "updatedAt": "2026-11-25T19:30:00Z",
            "isEstimated": False,
            "estimationMethod": None,
            "source": "Electricity Maps",
        },
    }


class ElectricityMapsTests(unittest.TestCase):
    def test_valid_sample_retains_region_and_accounting_metadata(self) -> None:
        result = parse_observation(payload(), site="tacc", max_age_seconds=7200, retrieved_at=NOW)
        self.assertEqual(result.zone, "US-TEX-ERCO")
        self.assertEqual(result.intensity_gco2e_per_kwh, 350)
        self.assertEqual(result.emission_factor_type, "direct")
        self.assertTrue(result.flow_traced)
        self.assertFalse(result.is_estimated)
        self.assertEqual(result.observed_at, "2026-11-25T19:00:00+00:00")

    def test_zero_is_valid_but_missing_and_nonfinite_values_are_not(self) -> None:
        self.assertEqual(parse_observation(payload(0), site="tacc", max_age_seconds=7200, retrieved_at=NOW).intensity_gco2e_per_kwh, 0)
        for invalid in (None, -1, float("nan"), float("inf"), True):
            with self.subTest(value=invalid), self.assertRaises(CarbonDataError):
                parse_observation(payload(invalid), site="tacc", max_age_seconds=7200, retrieved_at=NOW)

    def test_stale_and_future_observations_are_rejected(self) -> None:
        with self.assertRaisesRegex(CarbonDataError, "stale"):
            parse_observation(payload(), site="tacc", max_age_seconds=1800, retrieved_at=NOW)
        future = payload()
        future["data"]["datetime"] = "2026-11-25T20:10:00Z"
        with self.assertRaisesRegex(CarbonDataError, "future"):
            parse_observation(future, site="tacc", max_age_seconds=7200, retrieved_at=NOW)

    def test_unknown_units_and_timezone_are_not_silently_accepted(self) -> None:
        wrong_unit = payload()
        wrong_unit["unit"] = "watts"
        with self.assertRaisesRegex(CarbonDataError, "units"):
            parse_observation(wrong_unit, site="tacc", max_age_seconds=7200, retrieved_at=NOW)
        wrong_time = payload()
        wrong_time["data"]["datetime"] = "2026-11-25T19:00:00"
        with self.assertRaisesRegex(CarbonDataError, "timezone"):
            parse_observation(wrong_time, site="tacc", max_age_seconds=7200, retrieved_at=NOW)

    def test_fetch_sends_key_in_header_and_uses_explicit_location(self) -> None:
        response = payload()
        response["data"]["datetime"] = datetime.now(timezone.utc).isoformat()
        encoded = json.dumps(response).encode()
        with patch("ecocontinuum.electricitymaps.urlopen", return_value=io.BytesIO(encoded)) as request:
            result = fetch_latest(api_key="test-secret", site="tacc", zone="US-TEX-ERCO")
        sent = request.call_args.args[0]
        self.assertEqual(sent.get_header("Auth-token"), "test-secret")
        self.assertNotIn("test-secret", sent.full_url)
        self.assertIn("zone=US-TEX-ERCO", sent.full_url)
        self.assertIn("emissionFactorType=direct", sent.full_url)
        self.assertEqual(result.zone, "US-TEX-ERCO")

    def test_http_error_is_reported_without_response_body(self) -> None:
        error = HTTPError("https://example.invalid", 401, "Unauthorized", {}, None)
        with patch("ecocontinuum.electricitymaps.urlopen", side_effect=error):
            with self.assertRaisesRegex(CarbonDataError, "HTTP 401"):
                fetch_latest(api_key="test-secret", site="tacc", zone="US-TEX-ERCO")

    def test_network_error_identifies_certificate_and_dns_failures(self) -> None:
        for reason, expected in (
            (ssl.SSLCertVerificationError("certificate failure"), "certificate verification failed"),
            (socket.gaierror("name resolution failure"), "resolve"),
            (TimeoutError("timeout"), "timed out"),
        ):
            with self.subTest(reason=reason), patch("ecocontinuum.electricitymaps.urlopen", side_effect=URLError(reason)):
                with self.assertRaisesRegex(CarbonDataError, expected):
                    fetch_latest(api_key="test-secret", site="tacc", zone="US-TEX-ERCO")

    def test_macos_uses_system_ca_bundle_only_when_default_is_missing(self) -> None:
        paths = SimpleNamespace(cafile=None, capath=None)
        with patch.dict(os.environ, {"SSL_CERT_FILE": "", "SSL_CERT_DIR": ""}), \
             patch("ecocontinuum.electricitymaps.sys.platform", "darwin"), \
             patch("ecocontinuum.electricitymaps.ssl.get_default_verify_paths", return_value=paths), \
             patch("ecocontinuum.electricitymaps.os.path.isfile", return_value=True), \
             patch("ecocontinuum.electricitymaps.ssl.create_default_context") as factory:
            _https_context()
            factory.return_value.load_verify_locations.assert_called_once_with(cafile="/etc/ssl/cert.pem")

    def test_macos_respects_explicit_ca_configuration(self) -> None:
        paths = SimpleNamespace(cafile=None, capath=None)
        with patch.dict(os.environ, {"SSL_CERT_FILE": "/custom/ca.pem", "SSL_CERT_DIR": ""}), \
             patch("ecocontinuum.electricitymaps.sys.platform", "darwin"), \
             patch("ecocontinuum.electricitymaps.ssl.get_default_verify_paths", return_value=paths), \
             patch("ecocontinuum.electricitymaps.os.path.isfile", return_value=True), \
             patch("ecocontinuum.electricitymaps.ssl.create_default_context") as factory:
            _https_context()
            factory.return_value.load_verify_locations.assert_not_called()

    def test_missing_location_and_conflicting_location_fail_before_request(self) -> None:
        with patch("ecocontinuum.electricitymaps.urlopen") as request:
            with self.assertRaisesRegex(CarbonDataError, "zone or both"):
                fetch_latest(api_key="test-secret", site="tacc")
            with self.assertRaisesRegex(CarbonDataError, "not both"):
                fetch_latest(api_key="test-secret", site="tacc", zone="X", latitude=1, longitude=2)
            request.assert_not_called()


if __name__ == "__main__":
    unittest.main()

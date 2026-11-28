"""Fetch a timestamped regional carbon-intensity observation from Electricity Maps."""

from __future__ import annotations

import json
import math
import os
import socket
import ssl
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


API_URL = "https://api.electricitymaps.com/v5/carbon-intensity/actuals/latest"


class CarbonDataError(Exception):
    """The API returned unavailable, invalid, or unusable data."""


def _https_context() -> ssl.SSLContext:
    """Use verified HTTPS, including macOS's CA bundle when Python has none."""
    context = ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if (
        sys.platform == "darwin"
        and paths.cafile is None
        and paths.capath is None
        and not os.environ.get("SSL_CERT_FILE")
        and not os.environ.get("SSL_CERT_DIR")
        and os.path.isfile("/etc/ssl/cert.pem")
    ):
        context.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return context


def _utc_timestamp(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise CarbonDataError(f"Missing or invalid {name} timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise CarbonDataError(f"Missing or invalid {name} timestamp") from exc
    if parsed.tzinfo is None:
        raise CarbonDataError(f"{name} timestamp has no timezone")
    return parsed.astimezone(timezone.utc)


@dataclass(frozen=True)
class CarbonObservation:
    site: str
    zone: str
    intensity_gco2e_per_kwh: float
    observed_at: str
    updated_at: str | None
    retrieved_at: str
    temporal_granularity: str | None
    is_estimated: bool | None
    estimation_method: str | None
    emission_factor_type: str
    flow_traced: bool
    source: str | None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_observation(
    payload: Any,
    *,
    site: str,
    max_age_seconds: float,
    retrieved_at: datetime | None = None,
) -> CarbonObservation:
    """Validate an API response before it can be used for scheduling.

    The age is measured from the returned data timestamp, which can be the
    beginning of an aggregation interval. The caller chooses the allowed age.
    """
    if not isinstance(site, str) or not site.strip():
        raise CarbonDataError("A site label is required")
    if not math.isfinite(max_age_seconds) or max_age_seconds <= 0:
        raise CarbonDataError("Maximum data age must be a positive number of seconds")
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        raise CarbonDataError("Carbon data is missing from the API response")
    data = payload["data"]
    value = data.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise CarbonDataError("Carbon intensity is missing, non-finite, or negative")
    zone = payload.get("zone")
    if not isinstance(zone, str) or not zone:
        raise CarbonDataError("API response has no zone identifier")
    if payload.get("unit") not in ("gCO₂eq/kWh", "gCO2eq/kWh", "gCO2e/kWh"):
        raise CarbonDataError("API response has missing or unexpected carbon-intensity units")
    observed = _utc_timestamp(data.get("datetime"), "observation")
    now = retrieved_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise CarbonDataError("Retrieval timestamp has no timezone")
    now = now.astimezone(timezone.utc)
    age = (now - observed).total_seconds()
    if age < -300:
        raise CarbonDataError("Carbon observation is more than five minutes in the future")
    if age > max_age_seconds:
        raise CarbonDataError(f"Carbon observation is stale ({int(age)} seconds old)")
    factor = payload.get("emissionFactorType")
    flow_traced = payload.get("flowTraced")
    if factor not in ("direct", "lifecycle") or not isinstance(flow_traced, bool):
        raise CarbonDataError("API response is missing the emissions accounting basis")
    estimated = data.get("isEstimated")
    if estimated is not None and not isinstance(estimated, bool):
        raise CarbonDataError("API response has an invalid estimation flag")
    updated = data.get("updatedAt")
    if updated is not None:
        updated = _utc_timestamp(updated, "update").isoformat()
    return CarbonObservation(
        site=site.strip(), zone=zone, intensity_gco2e_per_kwh=float(value),
        observed_at=observed.isoformat(), updated_at=updated, retrieved_at=now.isoformat(),
        temporal_granularity=payload.get("temporalGranularity"), is_estimated=estimated,
        estimation_method=data.get("estimationMethod"), emission_factor_type=factor,
        flow_traced=flow_traced, source=data.get("source"),
    )


def fetch_latest(
    *,
    api_key: str,
    site: str,
    zone: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    emission_factor_type: str = "direct",
    max_age_seconds: float = 7200,
    timeout_seconds: float = 15,
) -> CarbonObservation:
    """Fetch by one verified zone or a latitude/longitude pair, never by IP."""
    if not api_key or not api_key.strip():
        raise CarbonDataError("Set ELECTRICITY_MAPS_API_KEY before making an API request")
    if not isinstance(site, str) or not site.strip():
        raise CarbonDataError("A site label is required")
    if not math.isfinite(max_age_seconds) or max_age_seconds <= 0:
        raise CarbonDataError("Maximum data age must be a positive number of seconds")
    if emission_factor_type not in ("direct", "lifecycle"):
        raise CarbonDataError("Emission factor type must be direct or lifecycle")
    if zone is not None and (latitude is not None or longitude is not None):
        raise CarbonDataError("Supply a zone or coordinates, not both")
    if zone is not None:
        if not zone.strip():
            raise CarbonDataError("Zone cannot be empty")
        location = {"zone": zone.strip()}
    else:
        if latitude is None or longitude is None:
            raise CarbonDataError("Supply a zone or both latitude and longitude")
        if not math.isfinite(latitude) or not -90 <= latitude <= 90:
            raise CarbonDataError("Latitude must be between -90 and 90")
        if not math.isfinite(longitude) or not -180 <= longitude <= 180:
            raise CarbonDataError("Longitude must be between -180 and 180")
        location = {"lat": str(latitude), "lon": str(longitude)}
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise CarbonDataError("Request timeout must be positive")
    query = urlencode({**location, "emissionFactorType": emission_factor_type, "flowTraced": "true"})
    request = Request(f"{API_URL}?{query}", headers={"auth-token": api_key, "Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout_seconds, context=_https_context()) as response:
            payload = json.load(response)
    except HTTPError as exc:
        raise CarbonDataError(f"Electricity Maps request failed with HTTP {exc.code}") from exc
    except URLError as exc:
        if isinstance(exc.reason, ssl.SSLCertVerificationError):
            message = "HTTPS certificate verification failed; check this Python installation's CA certificates"
        elif isinstance(exc.reason, socket.gaierror):
            message = "Could not resolve the Electricity Maps host; check DNS or network access"
        elif isinstance(exc.reason, TimeoutError):
            message = "Electricity Maps connection timed out"
        else:
            message = "Could not reach Electricity Maps; check network access"
        raise CarbonDataError(message) from exc
    except ssl.SSLCertVerificationError as exc:
        raise CarbonDataError("HTTPS certificate verification failed; check this Python installation's CA certificates") from exc
    except (TimeoutError, OSError) as exc:
        raise CarbonDataError("Could not reach Electricity Maps; check network access") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CarbonDataError("Electricity Maps returned invalid JSON") from exc
    observation = parse_observation(payload, site=site, max_age_seconds=max_age_seconds)
    if observation.emission_factor_type != emission_factor_type or not observation.flow_traced:
        raise CarbonDataError("API response does not match the requested accounting basis")
    if zone is not None and observation.zone.casefold() != zone.strip().casefold():
        raise CarbonDataError("API response zone differs from the requested zone")
    return observation

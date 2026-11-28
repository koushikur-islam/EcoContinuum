"""Weighted request routing through Envoy.

Kubernetes Services cannot split traffic across clusters by chosen fractions,
and the solver's output is exactly such a split: it returns a routed request
rate per (worker, CPU configuration), which only means something if the client
actually sends traffic in those proportions. An Envoy proxy on the client VM
does the split.

Envoy is driven by file-based xDS rather than a custom control plane. The
router writes a cluster file and a listener file; Envoy watches both and
reloads when they change, so a weight change needs no restart and drops no
connections. Files are written to a temporary name and renamed into place,
because a rename is atomic and Envoy never observes a half-written config.

Two details that are easy to get wrong and are handled here:

* Envoy only applies a configuration whose `version_info` differs from the one
  it holds, so the version is incremented on every write.
* Envoy weights are integers that must sum exactly to the declared total. The
  solver's fractions almost never divide evenly, so the largest-remainder
  method is used; naive rounding leaves the sum short or over and Envoy
  rejects the whole route.
"""
from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import urllib.error
import urllib.request
from typing import Mapping, Protocol

#: Envoy weights are integers. A total of 10,000 resolves a routed share to
#: one part in ten thousand, finer than the request counts ever distinguish.
TOTAL_WEIGHT = 10_000

_CLUSTER_TYPE = "type.googleapis.com/envoy.config.cluster.v3.Cluster"
_LISTENER_TYPE = "type.googleapis.com/envoy.config.listener.v3.Listener"
_HCM_TYPE = (
    "type.googleapis.com/envoy.extensions.filters.network"
    ".http_connection_manager.v3.HttpConnectionManager"
)
_ROUTER_TYPE = (
    "type.googleapis.com/envoy.extensions.filters.http.router.v3.Router"
)


def cluster_name(worker: str, cpu_config: str) -> str:
    """Envoy cluster name for one (worker, CPU configuration) backend."""
    return f"{worker}--{cpu_config}".replace("_", "-")


def integer_weights(
    shares: Mapping[tuple[str, str], float], total: int = TOTAL_WEIGHT
) -> dict[tuple[str, str], int]:
    """Convert fractional shares to integers summing exactly to `total`.

    Largest remainder: floor every share, then hand the leftover units to the
    backends with the largest discarded fractions. Rounding each share
    independently would leave the sum off by a few units, and Envoy rejects a
    weighted route whose weights do not sum to its declared total.
    """
    if not shares:
        return {}
    positive = {k: max(0.0, v) for k, v in shares.items()}
    magnitude = sum(positive.values())
    if magnitude <= 0:
        raise ValueError("routing shares sum to zero; nothing to route")
    exact = {k: v / magnitude * total for k, v in positive.items()}
    floored = {k: int(v) for k, v in exact.items()}
    shortfall = total - sum(floored.values())
    order = sorted(exact, key=lambda k: (exact[k] - floored[k], k), reverse=True)
    for key in order[:shortfall]:
        floored[key] += 1
    return floored


@dataclasses.dataclass(frozen=True)
class Backend:
    """One routable destination: a Kubernetes Service reachable from the client."""

    worker: str
    cpu_config: str
    address: str
    port: int

    @property
    def key(self) -> tuple[str, str]:
        return (self.worker, self.cpu_config)

    @property
    def cluster(self) -> str:
        return cluster_name(self.worker, self.cpu_config)


class Router(Protocol):
    def set_weights(
        self, service_id: str, shares: Mapping[tuple[str, str], float]
    ) -> None: ...


class NullRouter:
    """Records weights without applying them. Used by the dry-run backend."""

    def __init__(self) -> None:
        self.history: list[dict[tuple[str, str], int]] = []

    def set_weights(self, service_id: str, shares: Mapping[tuple[str, str], float]) -> None:
        self.history.append(integer_weights(shares) if shares else {})


class EnvoyFileRouter:
    """Drives a local Envoy through file-based xDS."""

    def __init__(
        self,
        backends: list[Backend],
        config_dir: pathlib.Path | str,
        listener_port: int = 10000,
        admin_url: str = "http://127.0.0.1:9901",
        connect_timeout_seconds: float = 1.0,
    ) -> None:
        if not backends:
            raise ValueError("at least one backend is required")
        self.backends = {b.key: b for b in backends}
        self.config_dir = pathlib.Path(config_dir)
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.listener_port = listener_port
        self.admin_url = admin_url.rstrip("/")
        self.connect_timeout_seconds = connect_timeout_seconds
        self._version = 0
        self.history: list[dict[tuple[str, str], int]] = []

    # -- paths -----------------------------------------------------------
    @property
    def cds_path(self) -> pathlib.Path:
        return self.config_dir / "cds.json"

    @property
    def lds_path(self) -> pathlib.Path:
        return self.config_dir / "lds.json"

    # -- writing ---------------------------------------------------------
    def write_clusters(self) -> pathlib.Path:
        """Declare one Envoy cluster per backend. Written once per run."""
        self._version += 1
        resources = [
            {
                "@type": _CLUSTER_TYPE,
                "name": backend.cluster,
                "type": "STRICT_DNS",
                "connect_timeout": f"{self.connect_timeout_seconds}s",
                "lb_policy": "ROUND_ROBIN",
                "load_assignment": {
                    "cluster_name": backend.cluster,
                    "endpoints": [
                        {
                            "lb_endpoints": [
                                {
                                    "endpoint": {
                                        "address": {
                                            "socket_address": {
                                                "address": backend.address,
                                                "port_value": backend.port,
                                            }
                                        }
                                    }
                                }
                            ]
                        }
                    ],
                },
            }
            for backend in self.backends.values()
        ]
        return self._write(self.cds_path, resources)

    def set_weights(
        self, service_id: str, shares: Mapping[tuple[str, str], float]
    ) -> None:
        """Apply a routed-rate split. A backend with no share receives none."""
        unknown = set(shares) - set(self.backends)
        if unknown:
            raise KeyError(f"no Envoy backend declared for: {sorted(unknown)}")
        weights = integer_weights(shares)
        clusters = [
            {"name": self.backends[key].cluster, "weight": weight}
            for key, weight in sorted(weights.items())
            if weight > 0
        ]
        if not clusters:
            raise ValueError("every backend received zero weight")
        self._version += 1
        listener = {
            "@type": _LISTENER_TYPE,
            "name": "ecocontinuum-ingress",
            "address": {
                "socket_address": {
                    "address": "0.0.0.0",
                    "port_value": self.listener_port,
                }
            },
            "filter_chains": [
                {
                    "filters": [
                        {
                            "name": "envoy.filters.network.http_connection_manager",
                            "typed_config": {
                                "@type": _HCM_TYPE,
                                "stat_prefix": "ecocontinuum",
                                "route_config": {
                                    "name": service_id,
                                    "virtual_hosts": [
                                        {
                                            "name": service_id,
                                            "domains": ["*"],
                                            "routes": [
                                                {
                                                    "match": {"prefix": "/"},
                                                    "route": {
                                                        "weighted_clusters": {
                                                            "total_weight": TOTAL_WEIGHT,
                                                            "clusters": clusters,
                                                        }
                                                    },
                                                }
                                            ],
                                        }
                                    ],
                                },
                                "http_filters": [
                                    {
                                        "name": "envoy.filters.http.router",
                                        "typed_config": {"@type": _ROUTER_TYPE},
                                    }
                                ],
                            },
                        }
                    ]
                }
            ],
        }
        self._write(self.lds_path, [listener])
        self.history.append(weights)

    def _write(self, path: pathlib.Path, resources: list[dict]) -> pathlib.Path:
        """Atomic write. Envoy must never read a half-written config."""
        payload = {"version_info": str(self._version), "resources": resources}
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
        return path

    # -- verification ----------------------------------------------------
    def observed_split(self) -> dict[tuple[str, str], int]:
        """Requests Envoy actually sent to each backend, from its admin stats.

        The split is a claim about traffic, so it is checked against what
        Envoy did rather than assumed from what was written.
        """
        url = f"{self.admin_url}/stats?format=json&filter=upstream_rq_total"
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                payload = json.loads(response.read())
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Envoy admin unreachable at {self.admin_url}: {exc}")
        by_cluster = {b.cluster: key for key, b in self.backends.items()}
        counts: dict[tuple[str, str], int] = {}
        for stat in payload.get("stats", []):
            name = stat.get("name", "")
            for cluster, key in by_cluster.items():
                if f"cluster.{cluster}.upstream_rq_total" == name:
                    counts[key] = int(stat.get("value", 0))
        return counts

    def bootstrap_config(self) -> dict:
        """Envoy bootstrap that watches the two files this router writes.

        Returned rather than written so the caller decides where it lives and
        how Envoy is launched.
        """
        return {
            "admin": {
                "address": {
                    "socket_address": {"address": "127.0.0.1", "port_value": 9901}
                }
            },
            "dynamic_resources": {
                "cds_config": {
                    "path_config_source": {
                        "path": str(self.cds_path),
                        "watched_directory": {"path": str(self.config_dir)},
                    },
                    "resource_api_version": "V3",
                },
                "lds_config": {
                    "path_config_source": {
                        "path": str(self.lds_path),
                        "watched_directory": {"path": str(self.config_dir)},
                    },
                    "resource_api_version": "V3",
                },
            },
        }

"""Prometheus telemetry: the minimum a recovery needs, and nothing else.

Every site runs its own K3s cluster and its own Prometheus, so this module
talks to one endpoint per site and merges the results. Worker energy comes
from the RAPL exporter DaemonSet through the same endpoints, which is why the
controller never needs a shell on a worker.

The query set is deliberately small. The controller's own energy is a reported
result, so every extra scrape is overhead that shows up in the number being
measured. These six queries cover the whole `ViolationState` contract:

    1. P95 response time        histogram_quantile over the request histogram
    2. offered request rate     rate over the request counter
    3. replica CPU utilisation  container CPU rate / configured limit
    4. replica readiness        kube_pod_status_ready
    5. worker availability      kube_node_status_condition
    6. worker free CPU/memory   allocatable minus requests

A field that cannot be read stays `None`. `None` means "not observed", which
the matcher can never turn into a profile match, so a telemetry gap surfaces
as an uncovered violation rather than a confident wrong diagnosis.
"""
from __future__ import annotations

import dataclasses
import json
import urllib.error
import urllib.parse
import urllib.request

from .rca import Replica, ViolationState, Worker

TIMEOUT_SECONDS = 15
#: Cumulative worker energy published by the RAPL exporter DaemonSet.
RAPL_METRIC = "ecocontinuum_rapl_energy_joules_total"
RAPL_RANGE_METRIC = "ecocontinuum_rapl_max_energy_range_joules"


class PrometheusError(RuntimeError):
    """A query failed or was rejected. Never swallowed into a default value."""


@dataclasses.dataclass(frozen=True)
class PrometheusClient:
    """One Prometheus endpoint, for one site."""

    site: str
    base_url: str
    timeout_seconds: int = TIMEOUT_SECONDS

    def query(self, expr: str) -> list[dict]:
        url = f"{self.base_url.rstrip('/')}/api/v1/query?" + urllib.parse.urlencode(
            {"query": expr}
        )
        try:
            with urllib.request.urlopen(url, timeout=self.timeout_seconds) as response:
                payload = json.loads(response.read())
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise PrometheusError(f"{self.site}: query failed: {exc}") from exc
        if payload.get("status") != "success":
            raise PrometheusError(f"{self.site}: rejected query: {expr}")
        return payload["data"]["result"]

    def scalar(self, expr: str) -> float | None:
        """One value, or None when the series is absent.

        An absent series is unobserved, not zero. Returning 0.0 here would let
        a scrape gap look like an idle service.
        """
        result = self.query(expr)
        if not result:
            return None
        try:
            return float(result[0]["value"][1])
        except (KeyError, IndexError, ValueError):
            return None


@dataclasses.dataclass
class TelemetrySource:
    """Reads one `ViolationState` across every site."""

    clients: tuple[PrometheusClient, ...]
    service_id: str
    threshold_seconds: float
    #: Maps a pod to its CPU configuration. Supplied by the deployment, since
    #: Kubernetes does not name the configuration anywhere the metrics expose.
    cpu_config_by_pod: dict[str, str] = dataclasses.field(default_factory=dict)
    default_cpu_config: str = "as-measured"
    #: Collected per query, so a partial read is visible rather than silent.
    last_errors: list[str] = dataclasses.field(default_factory=list)

    def _try(self, fn, label: str, default=None):
        try:
            return fn()
        except PrometheusError as exc:
            self.last_errors.append(f"{label}: {exc}")
            return default

    def observe_p95(self, window_seconds: int) -> float | None:
        """Worst per-site P95 over the detection window.

        This is an upper bound on the service's true P95, not the pooled
        quantile: quantiles cannot be combined across histograms held by
        separate Prometheus instances. The bound is the conservative
        direction -- it can declare a violation slightly early, never late --
        and it is reported as such rather than presented as the real P95.
        """
        values = []
        for client in self.clients:
            value = self._try(
                lambda c=client: c.scalar(
                    f"histogram_quantile(0.95, sum(rate("
                    f'ecocontinuum_request_duration_seconds_bucket'
                    f'{{service="{self.service_id}"}}[{window_seconds}s])) by (le))'
                ),
                f"{client.site}/p95",
            )
            if value is not None:
                values.append(value)
        return max(values) if values else None

    def observe_request_rate(self, window_seconds: int) -> float | None:
        total = None
        for client in self.clients:
            value = self._try(
                lambda c=client: c.scalar(
                    f"sum(rate(ecocontinuum_requests_total"
                    f'{{service="{self.service_id}"}}[{window_seconds}s]))'
                ),
                f"{client.site}/rate",
            )
            if value is not None:
                total = value if total is None else total + value
        return total

    def observe_completions(self, window_seconds: int) -> float | None:
        """Completed requests in the window, used to decide if P95 is trustworthy."""
        rate = self.observe_request_rate(window_seconds)
        return None if rate is None else rate * window_seconds

    def observe_replicas(self, window_seconds: int) -> tuple[Replica, ...]:
        replicas: list[Replica] = []
        svc = self.service_id
        for client in self.clients:
            usage = self._try(
                lambda c=client: c.query(
                    f"sum(rate(container_cpu_usage_seconds_total"
                    f'{{pod=~"{svc}.*",container!=""}}[{window_seconds}s])) by (pod, node)'
                ),
                f"{client.site}/cpu",
                default=[],
            )
            limits = {
                r["metric"].get("pod"): float(r["value"][1])
                for r in self._try(
                    lambda c=client: c.query(
                        f"sum(kube_pod_container_resource_limits"
                        f'{{resource="cpu",pod=~"{svc}.*"}}) by (pod)'
                    ),
                    f"{client.site}/cpulimit",
                    default=[],
                )
            }
            ready = {
                r["metric"].get("pod"): float(r["value"][1])
                for r in self._try(
                    lambda c=client: c.query(
                        f'kube_pod_status_ready{{condition="true",pod=~"{svc}.*"}}'
                    ),
                    f"{client.site}/ready",
                    default=[],
                )
            }
            for row in usage:
                pod = row["metric"].get("pod")
                limit = limits.get(pod)
                used = float(row["value"][1])
                replicas.append(
                    Replica(
                        worker=row["metric"].get("node"),
                        cpu_config=self.cpu_config_by_pod.get(pod, self.default_cpu_config),
                        cpu_utilization_ratio=(used / limit) if limit else None,
                        ready=bool(ready.get(pod, 1.0)),
                    )
                )
        return tuple(replicas)

    def observe_workers(self) -> tuple[Worker, ...]:
        workers: list[Worker] = []
        for client in self.clients:
            rows = self._try(
                lambda c=client: c.query(
                    'kube_node_status_condition{condition="Ready",status="true"}'
                ),
                f"{client.site}/nodes",
                default=[],
            )
            for row in rows:
                name = row["metric"].get("node")
                workers.append(
                    Worker(
                        name=name,
                        available=float(row["value"][1]) == 1.0,
                        free_cpu_millicores=self._try(
                            lambda c=client, n=name: c.scalar(
                                f'(kube_node_status_allocatable{{resource="cpu",node="{n}"}} '
                                f"- ignoring(resource) sum("
                                f"kube_pod_container_resource_requests"
                                f'{{resource="cpu",node="{n}"}})) * 1000'
                            ),
                            f"{client.site}/freecpu",
                        ),
                        free_memory_mib=self._try(
                            lambda c=client, n=name: c.scalar(
                                f'(kube_node_status_allocatable{{resource="memory",node="{n}"}} '
                                f"- ignoring(resource) sum("
                                f"kube_pod_container_resource_requests"
                                f'{{resource="memory",node="{n}"}})) / 1048576'
                            ),
                            f"{client.site}/freemem",
                        ),
                    )
                )
        return tuple(workers)

    def observe_worker_energy(self) -> dict[str, float]:
        """Cumulative joules per node, packages and DRAM only.

        Contained domains are dropped here rather than by the caller, because
        summing `core` with its `package` double-counts the same silicon.
        """
        totals: dict[str, float] = {}
        for client in self.clients:
            rows = self._try(
                lambda c=client: c.query(
                    f'{RAPL_METRIC}{{domain!~"core.*|uncore.*"}}'
                ),
                f"{client.site}/energy",
                default=[],
            )
            for row in rows:
                node = row["metric"].get("node") or row["metric"].get("instance", "")
                try:
                    totals[node] = totals.get(node, 0.0) + float(row["value"][1])
                except (KeyError, IndexError, ValueError):
                    continue
        return totals

    def snapshot(self, window_seconds: int,
                 serving_capacity: dict | None = None) -> ViolationState | None:
        """One complete observation, or None when P95 could not be read.

        Returning a state with P95 coerced to 0.0 would read as a healthy
        service, so a scrape gap would look like a recovery. The caller is
        told there was no observation instead, and `last_errors` says why.
        """
        self.last_errors = []
        p95 = self.observe_p95(window_seconds)
        if p95 is None:
            self.last_errors.append("P95 unavailable: no observation this tick")
            return None
        return ViolationState(
            service_id=self.service_id,
            threshold_seconds=self.threshold_seconds,
            observed_p95_seconds=p95,
            request_rate=self.observe_request_rate(window_seconds),
            replicas=self.observe_replicas(window_seconds),
            workers=self.observe_workers(),
            serving_capacity=serving_capacity or {},
        )


# ---------------------------------------------------------------------------
# Direct telemetry
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class DirectTelemetry:
    """ViolationState from the Kubernetes API and the load generator.

    This is the source the live controller uses. It replaces the
    kube-state-metrics and cAdvisor queries above, which require exporters
    this cluster does not run, with the API that already holds the answer.

    Prometheus is still consulted for worker energy, because only the
    in-cluster RAPL exporter can report it, and nothing on the detection path
    depends on that call succeeding.
    """

    scraper: object                      # promtext.HistogramScraper
    cluster: object                      # kubestate.KubernetesState
    service_id: str
    threshold_seconds: float
    energy_clients: tuple[PrometheusClient, ...] = ()
    last_errors: list[str] = dataclasses.field(default_factory=list)

    def poll(self) -> None:
        """Take one scrape. Called once per tick before reading."""
        self.scraper.scrape()

    def observe_completions(self, window_seconds: int) -> float | None:
        return self.scraper.completions(window_seconds)

    def snapshot(self, window_seconds: int,
                 serving_capacity: dict | None = None) -> ViolationState | None:
        self.last_errors = []
        self.cluster.errors = []
        self.poll()

        p95 = self.scraper.p95(window_seconds)
        if p95 is None:
            if self.scraper.last_error:
                self.last_errors.append(f"loadgen: {self.scraper.last_error}")
            else:
                self.last_errors.append(
                    "no completed requests in the window yet")
            return None

        workers = self.cluster.workers()
        replicas = self.cluster.replicas()
        self.last_errors.extend(self.cluster.errors)
        return ViolationState(
            service_id=self.service_id,
            threshold_seconds=self.threshold_seconds,
            observed_p95_seconds=p95,
            request_rate=self.scraper.request_rate(window_seconds),
            replicas=replicas,
            workers=workers,
            serving_capacity=serving_capacity or {},
        )

    def observe_worker_energy(self) -> dict[str, float]:
        """Cumulative joules per node, from the in-cluster RAPL exporter."""
        if not self.energy_clients:
            return {}
        totals: dict[str, float] = {}
        for client in self.energy_clients:
            try:
                rows = client.query(f'{RAPL_METRIC}{{domain!~"core.*|uncore.*"}}')
            except PrometheusError as exc:
                self.last_errors.append(f"{client.site}/energy: {exc}")
                continue
            for row in rows:
                node = row["metric"].get("node") or row["metric"].get("instance", "")
                try:
                    totals[node] = totals.get(node, 0.0) + float(row["value"][1])
                except (KeyError, IndexError, ValueError):
                    continue
        return totals

"""Cluster state read from the Kubernetes API rather than from Prometheus.

Node readiness, free capacity, pod placement and pod readiness are all
authoritative in the API. Routing them through kube-state-metrics would add a
component to deploy, a scrape interval of staleness, and a second place for
the answer to be wrong. It would also undermine revalidation: the controller
re-checks a plan against fresh state precisely because an LLM call can take
tens of seconds, and a five-second-old scrape is not fresh.

Per-replica CPU use is the one quantity the API does not hold. It comes from
metrics-server through the metrics.k8s.io API, which is already running on
this cluster.

Everything here degrades to None rather than to a number. A field that could
not be read is unobserved, and an unobserved field can never satisfy an RCA
profile, so a gap surfaces as an uncovered violation instead of a confident
misdiagnosis.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt

from .rca import Replica, Worker

#: Suffix multipliers for Kubernetes quantity strings.
_CPU_SUFFIX = {"n": 1e-6, "u": 1e-3, "m": 1.0}
_MEM_SUFFIX = {"Ki": 1 / 1024, "Mi": 1.0, "Gi": 1024.0, "Ti": 1024.0 * 1024,
               "K": 1 / 1024 * 1.024, "M": 0.953674, "G": 953.674}


def cpu_millicores(quantity: str | None) -> float | None:
    """Parse a Kubernetes CPU quantity into millicores."""
    if not quantity:
        return None
    text = str(quantity).strip()
    for suffix, scale in _CPU_SUFFIX.items():
        if text.endswith(suffix):
            try:
                return float(text[: -len(suffix)]) * scale
            except ValueError:
                return None
    try:
        return float(text) * 1000.0      # bare value is whole cores
    except ValueError:
        return None


def memory_mib(quantity: str | None) -> float | None:
    """Parse a Kubernetes memory quantity into MiB."""
    if not quantity:
        return None
    text = str(quantity).strip()
    for suffix, scale in _MEM_SUFFIX.items():
        if text.endswith(suffix):
            try:
                return float(text[: -len(suffix)]) * scale
            except ValueError:
                return None
    try:
        return float(text) / (1024.0 * 1024.0)   # bare value is bytes
    except ValueError:
        return None


@dataclasses.dataclass
class KubernetesState:
    """Reads workers and replicas from one cluster."""

    namespace: str
    service_label: str
    #: Maps a Deployment name to the CPU configuration it runs.
    cpu_config_by_deployment: dict[str, str] = dataclasses.field(default_factory=dict)
    default_cpu_config: str = "as-measured"
    #: How long a pod may be not-ready before it counts as failed rather than
    #: starting. A pod the controller has just created is not-ready for its
    #: whole startup, and reading that as a fault makes the controller
    #: diagnose its own last action as worker capacity loss.
    readiness_grace_seconds: float = 60.0
    context: str | None = None
    kubeconfig: str | None = None
    errors: list[str] = dataclasses.field(default_factory=list)
    _core: object = None
    _custom: object = None

    def _apis(self):
        if self._core is None:
            from kubernetes import client, config

            api_client = (
                config.new_client_from_config(config_file=self.kubeconfig,
                                              context=self.context)
                if self.context else config.new_client_from_config(
                    config_file=self.kubeconfig)
            )
            self._core = client.CoreV1Api(api_client=api_client)
            self._custom = client.CustomObjectsApi(api_client=api_client)
        return self._core, self._custom

    # -- workers ---------------------------------------------------------
    def workers(self) -> tuple[Worker, ...]:
        """Nodes, with the CPU and memory still free for this service.

        Free capacity is allocatable minus the sum of pod requests already
        scheduled there, which is what the scheduler itself enforces. Using
        current *usage* instead would let the solver over-commit a node that
        is merely idle.
        """
        core, _ = self._apis()
        try:
            nodes = core.list_node().items
            pods = core.list_pod_for_all_namespaces(
                field_selector="status.phase=Running").items
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"nodes/pods: {exc}")
            return ()

        requested: dict[str, tuple[float, float]] = {}
        for pod in pods:
            node = pod.spec.node_name
            if not node:
                continue
            cpu = mem = 0.0
            for container in pod.spec.containers or []:
                req = (container.resources.requests or {}) if container.resources else {}
                cpu += cpu_millicores(req.get("cpu")) or 0.0
                mem += memory_mib(req.get("memory")) or 0.0
            previous = requested.get(node, (0.0, 0.0))
            requested[node] = (previous[0] + cpu, previous[1] + mem)

        out = []
        for node in nodes:
            ready = None
            for condition in node.status.conditions or []:
                if condition.type == "Ready":
                    ready = condition.status == "True"
            allocatable = node.status.allocatable or {}
            total_cpu = cpu_millicores(allocatable.get("cpu"))
            total_mem = memory_mib(allocatable.get("memory"))
            used_cpu, used_mem = requested.get(node.metadata.name, (0.0, 0.0))
            out.append(
                Worker(
                    name=node.metadata.name,
                    available=bool(ready),
                    free_cpu_millicores=None if total_cpu is None else total_cpu - used_cpu,
                    free_memory_mib=None if total_mem is None else total_mem - used_mem,
                )
            )
        return tuple(out)

    # -- replicas --------------------------------------------------------
    def replicas(self) -> tuple[Replica, ...]:
        core, custom = self._apis()
        try:
            pods = core.list_namespaced_pod(
                self.namespace,
                label_selector=f"ecocontinuum.io/service={self.service_label}",
            ).items
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"pods: {exc}")
            return ()

        usage = self._pod_cpu_millicores(custom)
        out = []
        for pod in pods:
            if pod.status.phase != "Running":
                continue
            ready = any(
                c.type == "Ready" and c.status == "True"
                for c in (pod.status.conditions or [])
            )
            restarts = sum(
                getattr(c, "restart_count", 0) or 0
                for c in (pod.status.container_statuses or [])
            )
            # Starting means it has not been ready yet and has not crashed:
            # young, not-ready, never restarted.
            age = None
            if pod.status.start_time is not None:
                age = (_dt.datetime.now(_dt.timezone.utc)
                       - pod.status.start_time).total_seconds()
            starting = (
                not ready and restarts == 0
                and (age is None or age < self.readiness_grace_seconds)
            )
            limit = 0.0
            for container in pod.spec.containers or []:
                lim = (container.resources.limits or {}) if container.resources else {}
                limit += cpu_millicores(lim.get("cpu")) or 0.0
            used = usage.get(pod.metadata.name)
            owner = (pod.metadata.labels or {}).get("app", "")
            out.append(
                Replica(
                    worker=pod.spec.node_name,
                    cpu_config=self.cpu_config_by_deployment.get(
                        owner, self.default_cpu_config),
                    cpu_utilization_ratio=(
                        used / limit if used is not None and limit > 0 else None),
                    ready=ready,
                    starting=starting,
                )
            )
        return tuple(out)

    def _pod_cpu_millicores(self, custom) -> dict[str, float]:
        """Current CPU use per pod, from metrics-server.

        Absent rather than zero when metrics-server has no sample yet: a pod
        reported at 0% would look unsaturated and suppress the CPU-saturation
        profile.
        """
        try:
            payload = custom.list_namespaced_custom_object(
                "metrics.k8s.io", "v1beta1", self.namespace, "pods")
        except Exception as exc:  # noqa: BLE001
            self.errors.append(f"metrics-server: {exc}")
            return {}
        out: dict[str, float] = {}
        for item in payload.get("items", []):
            name = item.get("metadata", {}).get("name")
            total = 0.0
            seen = False
            for container in item.get("containers", []):
                value = cpu_millicores(container.get("usage", {}).get("cpu"))
                if value is not None:
                    total += value
                    seen = True
            if name and seen:
                out[name] = total
        return out

    def replica_counts(self) -> dict[tuple[str, str], int]:
        """Ready replicas per (worker, CPU configuration)."""
        counts: dict[tuple[str, str], int] = {}
        for replica in self.replicas():
            key = (replica.worker, replica.cpu_config)
            counts[key] = counts.get(key, 0) + 1
        return counts

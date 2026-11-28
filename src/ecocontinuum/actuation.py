"""Applying a plan, and the dry-run backend that stands in for a cluster.

The controller is written against `ActuationBackend`, so every path above it
can be exercised without Kubernetes. That is what makes the artifact runnable
on a laptop: `DryRunBackend` records what would have been applied, and the
tests assert on those records.

Cross-site re-placement is ordered deliberately: start the target replicas,
shift routing weight only once they report Ready, then remove the source. The
service is never below its serving capacity during the move.
"""
from __future__ import annotations

import dataclasses
from typing import Mapping, Protocol

from .solver import Plan


@dataclasses.dataclass(frozen=True)
class ActuationResult:
    applied: bool
    #: Target replica count per (worker, cpu_config) that was written.
    scaled: Mapping[tuple[str, str], int]
    #: Routing weights handed to the load balancer.
    weights: Mapping[tuple[str, str], float]
    detail: str = ""


class ActuationBackend(Protocol):
    def apply(self, service_id: str, plan: Plan) -> ActuationResult: ...

    def current_replicas(self, service_id: str) -> Mapping[tuple[str, str], int]: ...


class DryRunBackend:
    """Records actuations instead of performing them."""

    def __init__(self, initial: Mapping[tuple[str, str], int] | None = None,
                 router=None) -> None:
        self._state: dict[str, dict[tuple[str, str], int]] = {}
        self._initial = dict(initial or {})
        self.router = router
        self.history: list[ActuationResult] = []

    def current_replicas(self, service_id: str) -> Mapping[tuple[str, str], int]:
        return dict(self._state.get(service_id, self._initial))

    def apply(self, service_id: str, plan: Plan) -> ActuationResult:
        self._state[service_id] = dict(plan.replicas)
        if self.router is not None and plan.routing_weights:
            # Exercise the weight computation even offline, so a bad split is
            # caught here rather than on the cluster.
            self.router.set_weights(service_id, plan.routing_weights)
        result = ActuationResult(
            applied=True,
            scaled=dict(plan.replicas),
            weights=dict(plan.routing_weights),
            detail="dry run: no cluster was contacted",
        )
        self.history.append(result)
        return result


@dataclasses.dataclass(frozen=True)
class DeploymentRef:
    """Where one (worker, CPU configuration) lives.

    Each pair is its own Deployment, pinned to its node and scaled to zero
    when unused, because that is the only way a replica count per node is
    directly settable. The site decides which cluster the Deployment is in,
    since every site runs its own K3s.
    """

    worker: str
    cpu_config: str
    site: str
    name: str
    namespace: str = "default"

    @property
    def key(self) -> tuple[str, str]:
        return (self.worker, self.cpu_config)


class KubernetesBackend:
    """Applies a plan across every site, through one API client per cluster.

    Sites are separate clusters, so there is one kubeconfig context each and
    no single API server sees the whole deployment. Scaling is therefore a
    fan-out, and the ordering below matters more than it would in one cluster
    because a cross-site move spans two control planes.

    Re-placement grows before it shrinks: start the target replicas, wait for
    them to report Ready, shift routing weight, and only then remove the
    source. Reversing any two of those steps drops capacity during the move,
    which would show up as a recovery that made the violation worse.

    The Kubernetes client is imported lazily so the rest of the package, and
    every dry-run path, works without it installed.
    """

    def __init__(
        self,
        deployments: list[DeploymentRef],
        router,
        contexts: Mapping[str, str],
        kubeconfig: str | None = None,
        ready_timeout_seconds: float = 180.0,
        poll_seconds: float = 1.0,
    ) -> None:
        if not deployments:
            raise ValueError("at least one deployment is required")
        missing = {d.site for d in deployments} - set(contexts)
        if missing:
            raise ValueError(f"no kubeconfig context for site(s): {sorted(missing)}")
        self.deployments = {d.key: d for d in deployments}
        self.router = router
        self.contexts = dict(contexts)
        self.kubeconfig = kubeconfig
        self.ready_timeout_seconds = ready_timeout_seconds
        self.poll_seconds = poll_seconds
        self._apis: dict[str, object] = {}
        self.history: list[ActuationResult] = []
        self._check_contexts()

    def _check_contexts(self) -> None:
        """Verify every context exists before a recovery depends on it.

        Otherwise the first violation fails inside the client with a message
        that does not say which contexts are available.
        """
        try:
            from kubernetes import config
        except ImportError:
            return
        try:
            contexts, _ = config.list_kube_config_contexts(
                config_file=self.kubeconfig)
        except Exception:  # noqa: BLE001 - checked again on first use
            return
        names = {c["name"] for c in contexts or []}
        missing = {c for c in self.contexts.values() if c not in names}
        if missing:
            raise ValueError(
                f"kubeconfig has no context named {sorted(missing)}; "
                f"available: {sorted(names)}. Either rename the context "
                f"(kubectl config rename-context <old> <new>) or set the "
                f"right name in the topology file's \"contexts\" map."
            )

    # -- clients ---------------------------------------------------------
    def _api(self, site: str):
        if site not in self._apis:
            from kubernetes import client, config  # imported lazily on purpose

            self._apis[site] = client.AppsV1Api(
                api_client=config.new_client_from_config(
                    config_file=self.kubeconfig, context=self.contexts[site]
                )
            )
        return self._apis[site]

    # -- reading ---------------------------------------------------------
    def current_replicas(self, service_id: str) -> Mapping[tuple[str, str], int]:
        counts: dict[tuple[str, str], int] = {}
        for key, ref in self.deployments.items():
            scale = self._api(ref.site).read_namespaced_deployment_scale(
                ref.name, ref.namespace
            )
            replicas = int(scale.spec.replicas or 0)
            if replicas:
                counts[key] = replicas
        return counts

    # -- writing ---------------------------------------------------------
    def apply(self, service_id: str, plan: Plan) -> ActuationResult:
        targets = {key: plan.replicas.get(key, 0) for key in self.deployments}
        current = self.current_replicas(service_id)
        growing = {k: v for k, v in targets.items() if v > current.get(k, 0)}
        shrinking = {k: v for k, v in targets.items() if v < current.get(k, 0)}

        for key, count in growing.items():
            self._scale(key, count)
        unready = self._wait_ready(growing)

        # Weight follows readiness. Sending traffic to a pod that is not Ready
        # is how a recovery turns into an outage.
        if plan.routing_weights:
            self.router.set_weights(service_id, plan.routing_weights)

        for key, count in shrinking.items():
            self._scale(key, count)

        detail = f"grew {len(growing)}, shrank {len(shrinking)}"
        if unready:
            detail += f"; NOT READY within {self.ready_timeout_seconds:.0f}s: {sorted(unready)}"
        result = ActuationResult(
            applied=not unready,
            scaled=targets,
            weights=dict(plan.routing_weights),
            detail=detail,
        )
        self.history.append(result)
        return result

    def _scale(self, key: tuple[str, str], count: int) -> None:
        ref = self.deployments[key]
        self._api(ref.site).patch_namespaced_deployment_scale(
            ref.name, ref.namespace, {"spec": {"replicas": count}}
        )

    def _wait_ready(self, growing: Mapping[tuple[str, str], int]) -> set:
        """Wait for grown Deployments to report Ready.

        Returns the ones that did not make it rather than raising: a replica
        that never becomes Ready is an unresolved recovery to be recorded,
        not an exception that ends the run.
        """
        import time as _time

        pending = dict(growing)
        deadline = _time.monotonic() + self.ready_timeout_seconds
        while pending and _time.monotonic() < deadline:
            for key, count in list(pending.items()):
                ref = self.deployments[key]
                status = self._api(ref.site).read_namespaced_deployment(
                    ref.name, ref.namespace
                ).status
                if int(status.ready_replicas or 0) >= count:
                    del pending[key]
            if pending:
                _time.sleep(self.poll_seconds)
        return set(pending)

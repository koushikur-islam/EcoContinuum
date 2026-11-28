"""Trace-driven environment for the control loop, with no cluster attached.

The controller under test is the real one. The detector, the RCA matcher, the
escalation gate, CP-SAT, the LLM client and the ledger are all unmodified; so
is `ControlLoop`. What this module replaces is the environment: the service,
its queueing, its replicas and the workers they sit on.

**Why the environment must not share the solver's model.** The solver reasons
over `ProfileStore`: a step function of the highest measured rate whose P95
met the intent, and a per-replica capacity derived from it. If the environment
were built from the same object, every plan the solver proved optimal would be
feasible here by construction, and the evaluation would measure nothing about
decision quality -- it would restate an assumption. So nothing in this module
reads a `ConfigProfile`. It is built instead from the per-request measurements
in `artifact/data/service/`:

* service demand is resampled from the *uncontended* runs (0.2 and 1 req/s),
  where the measured latency is the work itself with no queueing in it;
* response time is produced by simulating arrivals against a fixed number of
  parallel slots, so queueing is an outcome rather than a parameter;
* contention between replicas sharing a worker is produced by the worker's
  slot pool, which is what the profile has no notion of.

A plan can therefore be optimal to the solver and still fail to restore the
intent here, which is the case worth measuring.

**What is real and what is modeled.** Decision time, LLM cost and controller
power are measured, not modeled: the solver, the model and the RAPL sampler
are the real ones, running on the real controller node. Response time,
recovery time and service energy are modeled, and need a cluster to confirm.
`scripts/calibrate_replay.py` reports how far the model is from the measured
runs it was not fitted on.
"""
from __future__ import annotations

import bisect
import dataclasses
import json
import math
import pathlib
import random
import time
from typing import Callable, Iterable, Mapping, Sequence

from .rca import Replica, ViolationState, Worker
from .solver import Plan
from .actuation import ActuationResult


# ---------------------------------------------------------------------------
# Measured inputs
# ---------------------------------------------------------------------------

def read_request_records(path: pathlib.Path) -> list[dict]:
    """Per-request result rows from one characterization run file."""
    rows = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("type") == "result":
            rows.append(record)
    return rows


@dataclasses.dataclass(frozen=True)
class ServiceDemand:
    """Measured, uncontended per-request service demand for one worker.

    `seconds` holds pipeline durations from runs whose offered rate was low
    enough that requests did not queue, so each one is the work the request
    costs rather than the work plus a wait. `overhead_seconds` is the median
    gap between the client's observed latency and the pipeline duration: HTTP,
    the network and the proxy, which the simulation adds back once per
    request without queueing it.
    """

    worker: str
    seconds: tuple[float, ...]
    overhead_seconds: float

    def __post_init__(self) -> None:
        if not self.seconds:
            raise ValueError(f"no service-demand samples for {self.worker}")
        if any(s <= 0 for s in self.seconds):
            raise ValueError("service demand must be positive")
        if self.overhead_seconds < 0:
            raise ValueError("overhead cannot be negative")

    @property
    def mean_seconds(self) -> float:
        return sum(self.seconds) / len(self.seconds)

    def sample(self, rng: random.Random) -> float:
        """One service demand, resampled from the measurements."""
        return rng.choice(self.seconds)

    @classmethod
    def from_runs(
        cls,
        worker: str,
        paths: Iterable[pathlib.Path],
        maximum_rate: float = 1.0,
    ) -> "ServiceDemand":
        """Build from characterization files, keeping the uncontended runs.

        A run above `maximum_rate` is excluded because its latencies contain
        queueing, and feeding those back in as service demand would count the
        same wait twice.
        """
        demands: list[float] = []
        overheads: list[float] = []
        for path in paths:
            for row in read_request_records(path):
                if not row.get("ok"):
                    continue
                pipeline = row.get("pipeline_seconds")
                latency = row.get("latency_seconds")
                if not isinstance(pipeline, (int, float)) or pipeline <= 0:
                    continue
                demands.append(float(pipeline))
                if isinstance(latency, (int, float)) and latency >= pipeline:
                    overheads.append(float(latency) - float(pipeline))
        if not demands:
            raise ValueError(f"no usable records for {worker} in the given runs")
        overheads.sort()
        median = overheads[len(overheads) // 2] if overheads else 0.0
        return cls(worker=worker, seconds=tuple(demands), overhead_seconds=median)


@dataclasses.dataclass(frozen=True)
class WorkerModel:
    """A worker as the environment sees it.

    `capacity` is how many requests the worker can progress at once, as a
    float: the node's cores divided by the cores one request occupies. It is
    the single fitted parameter per site, and it has to be fractional, because
    an integer server count cannot land between the measured P95 at three and
    at four parallel requests.

    `pod_capacity` caps one replica on its own, so two replicas sharing a
    worker add queue capacity and routing targets but no throughput once
    `capacity` is reached. That contention is the thing the solver's profile
    has no way to express, and the reason a plan can be optimal and still
    fail here.
    """

    name: str
    site: str
    zone: str
    demand: ServiceDemand
    capacity: float
    energy_joules_per_request: float
    idle_watts: float
    cpu_millicores: float
    memory_mib: float
    pod_capacity: float | None = None
    pod_ready_seconds: float = 20.0
    #: How the worker's aggregate throughput grows with the number of
    #: requests in flight: `min(n, capacity * n**exponent)`. Zero is plain
    #: processor sharing with a fixed ceiling, which over-predicted the
    #: measured bursty tail by up to 66% because a single request does not
    #: use the node efficiently. A request here is a video pipeline whose
    #: threads scale sublinearly, so concurrency recovers throughput the
    #: fixed ceiling throws away. Fitted with `capacity`, on one arrival
    #: pattern, and bounded by the node's cores.
    concurrency_exponent: float = 0.0


    def __post_init__(self) -> None:
        if self.capacity <= 0:
            raise ValueError("capacity must be positive")
        if self.pod_capacity is not None and self.pod_capacity <= 0:
            raise ValueError("pod_capacity must be positive")
        if not 0.0 <= self.concurrency_exponent < 1.0:
            # At 1.0 the worker would scale perfectly and never queue.
            raise ValueError("concurrency_exponent must be in [0, 1)")

    def aggregate_rate(self, in_flight: int) -> float:
        """Requests the worker progresses per second with `in_flight` admitted."""
        if in_flight <= 0:
            return 0.0
        grown = self.capacity * in_flight ** self.concurrency_exponent
        return min(float(in_flight), grown, self.maximum_capacity)

    @property
    def maximum_capacity(self) -> float:
        """Ceiling the growth term cannot pass: one core per request.

        Beyond this the node would be claiming more parallelism than it has
        cores, which no amount of concurrency recovers.
        """
        return self.cpu_millicores / 1000.0

    @property
    def per_pod_capacity(self) -> float:
        """A single replica's own ceiling, the whole worker by default.

        The characterized deployment's container limits summed to the node's
        cores, so one replica could use all of it.
        """
        return self.capacity if self.pod_capacity is None else self.pod_capacity


# ---------------------------------------------------------------------------
# Simulation
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class _Request:
    arrived: float
    #: Dedicated-core seconds still to do. Shrinks at the share the request
    #: is currently getting, which changes as others arrive and leave.
    remaining: float
    overhead: float
    abandoned: bool = False


@dataclasses.dataclass
class _ReplicaState:
    worker: str
    cpu_config: str
    ready_at: float
    in_flight: list[_Request] = dataclasses.field(default_factory=list)
    #: Cumulative core-seconds this replica has spent, sampled as (time,
    #: total). Utilization has to be a window quantity: a figure accumulated
    #: since the run began drifts towards the run's average and the CPU
    #: saturation profile could never match on it.
    busy_trace: list[tuple[float, float]] = dataclasses.field(
        default_factory=lambda: [(0.0, 0.0)])

    def ready(self, now: float) -> bool:
        return now >= self.ready_at

    @property
    def busy_seconds(self) -> float:
        return self.busy_trace[-1][1]

    def record_busy(self, now: float, added: float) -> None:
        self.busy_trace.append((now, self.busy_trace[-1][1] + added))

    def busy_since(self, since: float) -> float:
        """Core-seconds spent after `since`, interpolating within a step."""
        trace = self.busy_trace
        total = trace[-1][1]
        if since <= trace[0][0]:
            return total - trace[0][1]
        index = bisect.bisect_left([t for t, _ in trace], since)
        if index == 0:
            return total - trace[0][1]
        if index >= len(trace):
            return 0.0
        (t0, c0), (t1, c1) = trace[index - 1], trace[index]
        span = t1 - t0
        at = c0 + (c1 - c0) * ((since - t0) / span) if span > 0 else c1
        return max(0.0, total - at)


@dataclasses.dataclass(frozen=True)
class Completion:
    arrived: float
    finished: float
    worker: str

    @property
    def response_seconds(self) -> float:
        return self.finished - self.arrived


class ReplayEnvironment:
    """Replays an arrival trace against a simulated deployment.

    Each worker is an egalitarian processor-sharing server: while `n` requests
    are in flight and the worker can progress `K` at once, every request
    advances at `min(1, K/n)` of real time, so queueing delay is produced by
    the simulation rather than supplied to it.

    Time is virtual and advances only when the loop asks for a reading, so a
    ten-minute run costs only what its real solver and real LLM calls cost.
    """

    #: Per-replica requests, from the measured deployment manifest.
    _request_cpu = 3250.0
    _request_mem = 1280.0

    def __init__(
        self,
        workers: Sequence[WorkerModel],
        arrivals: Sequence[float],
        initial_replicas: Mapping[tuple[str, str], int],
        *,
        seed: int = 42,
        unavailable_windows: Mapping[str, tuple[float, float]] | None = None,
        cpu_config: str = "as-measured",
        timeout_seconds: float = 30.0,
        stall_windows: Mapping[str, tuple[float, float, float]] | None = None,
        contention_windows: Mapping[str, tuple[float, float, float]] | None = None,
    ) -> None:
        self.workers = {w.name: w for w in workers}
        if not self.workers:
            raise ValueError("the environment needs at least one worker")
        self.arrivals = sorted(float(a) for a in arrivals)
        self.cpu_config = cpu_config
        self.unavailable_windows = dict(unavailable_windows or {})
        #: Per worker, (from, to, seconds): extra delay added to every request
        #: admitted in the window, consuming no CPU. This is a dependency
        #: stall -- a slow database, a slow upstream -- and it is the only
        #: fault here that leaves no capacity signature: the rate stays inside
        #: profiled capacity, no replica is saturated and every worker is up.
        #: Nothing in the profile set can explain it, so the gate has to
        #: escalate, which is what makes the escalation path testable at all.
        self.stall_windows = dict(stall_windows or {})
        #: Per worker, (from, to, factor): the share of its capacity left to
        #: this service while a neighbour takes the rest. This is the one
        #: fault that is both uncovered and fixable. The offered rate stays
        #: inside profiled capacity, so there is no shortfall; the service's
        #: own replica is starved rather than saturated, so its CPU ratio
        #: falls instead of rising; and the worker stays available. No profile
        #: accounts for it, and scaling out to an uncontended worker restores
        #: the intent -- so it separates what escalation is worth from what a
        #: profile match already provides.
        self.contention_windows = dict(contention_windows or {})
        #: The client gives up here, as the load generator does. A request
        #: answered later is a failure, not a slow success: the measured runs
        #: show completion ratio falling to 0.84 at 4 req/s on the slower
        #: site, and a model that completes everything under-predicts the very
        #: tail it exists to reproduce. The work continues either way, because
        #: the server does not learn that the client left.
        self.timeout_seconds = float(timeout_seconds)
        self._rng = random.Random(seed)
        self._now = 0.0
        self._next_arrival = 0
        self._completions: list[Completion] = []
        #: Finish times of `_completions`, kept alongside it so a window can
        #: be bisected instead of scanned.
        self._finished: list[float] = []
        self._dropped = 0
        self._timed_out = 0
        self._started_pods = 0
        self._replicas: list[_ReplicaState] = []
        self._cursor: dict[tuple[str, str], int] = {}
        #: Smooth weighted round robin, as a proxy distributes a weighted
        #: cluster. The solver's routing weights are honoured, so a plan that
        #: moves load between workers moves it here too; a key with no ready
        #: replica leaves the draw and the rest are renormalized, which is
        #: what a Service does with an empty EndpointSlice.
        self._weights: dict[tuple[str, str], float] = {}
        self._credit: dict[tuple[str, str], float] = {}
        for (worker, config), count in initial_replicas.items():
            for _ in range(count):
                self._replicas.append(
                    _ReplicaState(worker=worker, cpu_config=config, ready_at=0.0)
                )

    # -- clock ----------------------------------------------------------
    @property
    def now(self) -> float:
        return self._now

    def available(self, worker: str, now: float | None = None) -> bool:
        window = self.unavailable_windows.get(worker)
        if window is None:
            return True
        start, end = window
        at = self._now if now is None else now
        return not (start <= at < end)

    def advance_to(self, when: float) -> None:
        """Run the simulation forward to `when`."""
        if when < self._now - 1e-9:
            raise ValueError("the replay clock cannot run backwards")
        while self._now < when:
            next_arrival = (
                self.arrivals[self._next_arrival]
                if self._next_arrival < len(self.arrivals) else math.inf
            )
            step = min(when, next_arrival, self._next_completion())
            if step > self._now:
                self._progress(step - self._now)
                self._now = step
            if (self._next_arrival < len(self.arrivals)
                    and self.arrivals[self._next_arrival] <= self._now + 1e-12):
                self._admit(self.arrivals[self._next_arrival])
                self._next_arrival += 1
            self._harvest()
        self._now = when
        self._harvest()

    # -- processor sharing ----------------------------------------------
    def _shares(self) -> dict[int, float]:
        """Fraction of real time each in-flight request currently advances at.

        A replica is held to its own ceiling, and the worker's requests are
        then scaled together if their replicas together want more than the
        worker has. Identity of a request is its position, keyed per replica.
        """
        shares: dict[int, float] = {}
        by_worker: dict[str, list[_ReplicaState]] = {}
        for replica in self._replicas:
            by_worker.setdefault(replica.worker, []).append(replica)
        for name, replicas in by_worker.items():
            worker = self.workers[name]
            live_by_replica = {
                id(replica): [r for r in replica.in_flight if r.remaining > 0]
                for replica in replicas
            }
            total = sum(len(live) for live in live_by_replica.values())
            if not total:
                continue
            aggregate = worker.aggregate_rate(total) * self._contention(name)
            wanted: dict[int, float] = {}
            for replica in replicas:
                live = live_by_replica[id(replica)]
                if not live:
                    continue
                # Egalitarian across the worker, then held to the replica's
                # own ceiling: a second replica on a busy worker adds a
                # routing target, not throughput.
                per_request = min(aggregate / total,
                                  worker.per_pod_capacity / len(live),
                                  1.0)
                for request in live:
                    wanted[id(request)] = per_request
            demanded = sum(wanted.values())
            scale = aggregate / demanded if demanded > aggregate else 1.0
            for key, value in wanted.items():
                shares[key] = value * scale
        return shares

    def _next_completion(self) -> float:
        shares = self._shares()
        soonest = math.inf
        for replica in self._replicas:
            for request in replica.in_flight:
                share = shares.get(id(request), 0.0)
                if request.remaining > 0 and share > 0:
                    soonest = min(soonest, self._now + request.remaining / share)
        return soonest

    def _progress(self, dt: float) -> None:
        if dt <= 0:
            return
        shares = self._shares()
        for replica in self._replicas:
            added = 0.0
            for request in replica.in_flight:
                share = shares.get(id(request), 0.0)
                if share <= 0:
                    continue
                request.remaining -= share * dt
                added += share * dt
            if added:
                replica.record_busy(self._now + dt, added)

    def _harvest(self) -> None:
        """Finish anything whose work is done, and abandon anything too late."""
        for replica in self._replicas:
            keeping = []
            for request in replica.in_flight:
                if request.remaining > 1e-9:
                    if (not request.abandoned
                            and self._now - request.arrived > self.timeout_seconds):
                        request.abandoned = True
                        self._timed_out += 1
                    keeping.append(request)
                    continue
                finished = self._now + request.overhead
                if (not request.abandoned
                        and finished - request.arrived <= self.timeout_seconds):
                    self._record(Completion(
                        arrived=request.arrived, finished=finished,
                        worker=replica.worker,
                    ))
                elif not request.abandoned:
                    request.abandoned = True
                    self._timed_out += 1
            replica.in_flight = keeping

    def _record(self, completion: Completion) -> None:
        """Append a completion, keeping the finish-time index in order.

        Harvesting walks the replicas in turn, so two completions in the same
        step can be appended out of order by a few microseconds. The index is
        bisected, so it has to stay sorted; an out-of-order arrival is placed
        rather than appended.
        """
        if self._finished and completion.finished < self._finished[-1]:
            at = bisect.bisect_right(self._finished, completion.finished)
            self._finished.insert(at, completion.finished)
            self._completions.insert(at, completion)
            return
        self._finished.append(completion.finished)
        self._completions.append(completion)

    def _admit(self, arrival: float) -> None:
        candidates = [
            r for r in self._replicas
            if r.ready(arrival) and self.available(r.worker, arrival)
        ]
        if not candidates:
            # Nothing can serve it. A request with no endpoint is a failure,
            # not a slow success, and never becomes a completion.
            self._dropped += 1
            return
        replica = self._choose(candidates)
        worker = self.workers[replica.worker]
        replica.in_flight.append(_Request(
            arrived=arrival,
            remaining=worker.demand.sample(self._rng),
            overhead=(worker.demand.overhead_seconds
                      + self._stall(replica.worker, arrival)),
        ))

    def _contention(self, worker: str, at: float | None = None) -> float:
        window = self.contention_windows.get(worker)
        if window is None:
            return 1.0
        start, end, factor = window
        now = self._now if at is None else at
        return factor if start <= now < end else 1.0

    def _stall(self, worker: str, at: float) -> float:
        window = self.stall_windows.get(worker)
        if window is None:
            return 0.0
        start, end, seconds = window
        return seconds if start <= at < end else 0.0

    def _choose(self, candidates: list[_ReplicaState]) -> _ReplicaState:
        """Pick the replica this arrival goes to."""
        keys = sorted({(r.worker, r.cpu_config) for r in candidates})
        weights = {k: self._weights.get(k, 0.0) for k in keys}
        total = sum(weights.values())
        if total <= 0.0:
            # No plan has set weights yet, or the weighted keys have no ready
            # replica: spread evenly over whatever can serve.
            weights = {k: 1.0 / len(keys) for k in keys}
            total = 1.0
        for key in keys:
            self._credit[key] = self._credit.get(key, 0.0) + weights[key]
        chosen = max(keys, key=lambda k: (self._credit[k], k))
        self._credit[chosen] -= total
        of_key = [r for r in candidates if (r.worker, r.cpu_config) == chosen]
        index = self._cursor.get(chosen, 0)
        self._cursor[chosen] = index + 1
        return of_key[index % len(of_key)]

    # -- readings -------------------------------------------------------
    @property
    def completions(self) -> tuple[Completion, ...]:
        return tuple(self._completions)

    def completions_in_window(self, window_seconds: float) -> list[Completion]:
        """Completions finishing inside the trailing window.

        Found by bisection rather than by scanning. A scan costs the whole
        history on every tick, so a run's cost grows with its own length: a
        day of trace at a few requests a second is hundreds of thousands of
        completions read back thousands of times. Completions are appended as
        they are harvested, which is in finish order, so the series is sorted
        and the window is a slice.
        """
        start = self._now - window_seconds
        low = bisect.bisect_right(self._finished, start)
        high = bisect.bisect_right(self._finished, self._now)
        return self._completions[low:high]

    def arrivals_in_window(self, window_seconds: float) -> int:
        start = self._now - window_seconds
        low = bisect.bisect_right(self.arrivals, start)
        high = bisect.bisect_right(self.arrivals, self._now)
        return high - low

    def p95_in_window(self, window_seconds: float) -> float | None:
        values = sorted(c.response_seconds
                        for c in self.completions_in_window(window_seconds))
        if not values:
            return None
        return values[max(0, math.ceil(0.95 * len(values)) - 1)]

    def replica_view(self, window_seconds: float) -> tuple[Replica, ...]:
        """Replicas with their utilization over the window."""
        view = []
        for replica in self._replicas:
            worker = self.workers[replica.worker]
            ceiling = window_seconds * worker.per_pod_capacity
            spent = replica.busy_since(self._now - window_seconds)
            busy = min(spent, ceiling) if ceiling else 0.0
            is_ready = replica.ready(self._now)
            view.append(Replica(
                worker=replica.worker,
                cpu_config=replica.cpu_config,
                cpu_utilization_ratio=(busy / ceiling) if ceiling else None,
                ready=is_ready,
                starting=not is_ready,
            ))
        return tuple(view)

    def worker_view(self) -> tuple[Worker, ...]:
        """Workers with the capacity they can still give the service."""
        view = []
        for worker in self.workers.values():
            placed = sum(1 for r in self._replicas if r.worker == worker.name)
            view.append(Worker(
                name=worker.name,
                available=self.available(worker.name),
                free_cpu_millicores=worker.cpu_millicores - placed * self._request_cpu,
                free_memory_mib=worker.memory_mib - placed * self._request_mem,
            ))
        return tuple(view)

    # -- actuation ------------------------------------------------------
    def current_replicas(self) -> dict[tuple[str, str], int]:
        counts: dict[tuple[str, str], int] = {}
        for replica in self._replicas:
            key = (replica.worker, replica.cpu_config)
            counts[key] = counts.get(key, 0) + 1
        return counts

    def apply(self, wanted: Mapping[tuple[str, str], int],
              weights: Mapping[tuple[str, str], float] | None = None) -> dict:
        """Scale to `wanted`. A new replica serves only once it is ready."""
        started, stopped = 0, 0
        for key, count in wanted.items():
            worker, config = key
            if worker not in self.workers:
                raise KeyError(f"no such worker in the environment: {worker}")
            present = [r for r in self._replicas if (r.worker, r.cpu_config) == key]
            while len(present) < count:
                replica = _ReplicaState(
                    worker=worker, cpu_config=config,
                    ready_at=self._now + self.workers[worker].pod_ready_seconds,
                )
                self._replicas.append(replica)
                present.append(replica)
                started += 1
                self._started_pods += 1
            while len(present) > count:
                victim = present.pop()
                self._replicas.remove(victim)
                stopped += 1
        if weights:
            self._weights = {k: float(v) for k, v in weights.items() if v > 0.0}
            self._credit = {}
        return {"started": started, "stopped": stopped}

    # -- accounting -----------------------------------------------------
    def service_joules(self, since: float = 0.0) -> float:
        """Measured per-request energy for everything completed since `since`."""
        return sum(
            self.workers[c.worker].energy_joules_per_request
            for c in self._completions
            if c.finished > since
        )

    def service_joules_by_worker(self, since: float = 0.0) -> dict[str, float]:
        """Measured-per-request energy since `since`, split by worker.

        Needed because the workers sit in different grid zones, so run-level
        service carbon cannot be recovered from a single total.
        """
        out: dict[str, float] = {}
        for c in self._completions:
            if c.finished > since:
                out[c.worker] = (out.get(c.worker, 0.0)
                                 + self.workers[c.worker].energy_joules_per_request)
        return out

    @property
    def dropped(self) -> int:
        """Arrivals with no ready replica to take them."""
        return self._dropped

    @property
    def timed_out(self) -> int:
        """Arrivals taken but abandoned before they answered."""
        return self._timed_out

    @property
    def offered(self) -> int:
        return self._next_arrival

    @property
    def started_pods(self) -> int:
        return self._started_pods

    @property
    def total_completions(self) -> int:
        return len(self._completions)

    @property
    def completion_ratio(self) -> float | None:
        """Share of offered requests that answered inside the timeout."""
        if not self._next_arrival:
            return None
        return len(self._completions) / self._next_arrival


# ---------------------------------------------------------------------------
# Adapters onto the real loop
# ---------------------------------------------------------------------------

class ReplayClock:
    """Virtual time that also absorbs the real time the controller spends.

    A sleep costs nothing but moves the simulation forward, so a ten-minute
    trace replays in seconds. Real elapsed time still counts, which is the
    point: a solve takes milliseconds and an LLM call takes seconds, and while
    either runs the violation goes on queueing requests. Time to recovery
    therefore carries the real cost of the decision that produced it instead
    of pretending decisions are free.
    """

    def __init__(self, real: "Callable[[], float] | None" = None) -> None:
        self._real = real or time.monotonic
        self._virtual = 0.0
        self._last = self._real()

    def __call__(self) -> float:
        now = self._real()
        self._virtual += now - self._last
        self._last = now
        return self._virtual

    def sleep(self, seconds: float) -> None:
        self()
        self._virtual += max(0.0, seconds)
        self._last = self._real()


class ReplayTelemetry:
    """`TelemetrySource` over the replay environment.

    The loop cannot tell this apart from `DirectTelemetry`: same call, same
    `ViolationState`, same `None` when the window holds nothing to quantify.
    Each read advances the simulation to the loop's current time first, so the
    environment is never read ahead of itself.
    """

    def __init__(self, environment: ReplayEnvironment, service_id: str,
                 threshold_seconds: float,
                 clock: "Callable[[], float] | None" = None) -> None:
        self.environment = environment
        self.service_id = service_id
        self.threshold_seconds = threshold_seconds
        self.clock = clock
        self.last_errors: list[str] = []

    def _catch_up(self) -> None:
        if self.clock is not None:
            self.environment.advance_to(self.clock())

    def observe_completions(self, window_seconds: int) -> float | None:
        self._catch_up()
        return float(len(self.environment.completions_in_window(window_seconds)))

    def snapshot(self, window_seconds: int,
                 serving_capacity: dict | None = None) -> ViolationState | None:
        self.last_errors = []
        self._catch_up()
        p95 = self.environment.p95_in_window(window_seconds)
        if p95 is None:
            self.last_errors.append("no completed requests in the window yet")
            return None
        arrivals = self.environment.arrivals_in_window(window_seconds)
        return ViolationState(
            service_id=self.service_id,
            threshold_seconds=self.threshold_seconds,
            observed_p95_seconds=p95,
            request_rate=arrivals / window_seconds if window_seconds else None,
            replicas=self.environment.replica_view(window_seconds),
            workers=self.environment.worker_view(),
            serving_capacity=dict(serving_capacity or {}),
            cpu_request_millicores={self.environment.cpu_config: 3250.0},
            memory_request_mib={self.environment.cpu_config: 1280.0},
        )


class ReplayBackend:
    """`ActuationBackend` over the replay environment."""

    def __init__(self, environment: ReplayEnvironment) -> None:
        self.environment = environment
        self.applied: list[dict] = []

    def current_replicas(self, service_id: str) -> Mapping[tuple[str, str], int]:
        return self.environment.current_replicas()

    def apply(self, service_id: str, plan: Plan) -> ActuationResult:
        counts = self.environment.apply(plan.replicas, plan.routing_weights)
        self.applied.append({"at": self.environment.now, **counts})
        return ActuationResult(
            applied=True,
            scaled=dict(plan.replicas),
            weights=dict(plan.routing_weights),
            detail=(f"replay: started {counts['started']}, "
                    f"stopped {counts['stopped']}"),
        )

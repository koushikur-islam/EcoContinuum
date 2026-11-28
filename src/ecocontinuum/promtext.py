"""Read a Prometheus text endpoint and compute a windowed quantile from it.

The controller needs two things the cluster does not already expose: the P95
response time the client observes, and the offered request rate. Both come
from the load generator, which runs as an ordinary process on the controller
rather than as a pod, so Kubernetes service discovery never finds it.

Scraping it directly removes that dependency. Prometheus is still used for
worker energy, which only the in-cluster RAPL exporter can supply, but
nothing on the detection path waits on a scrape interval any more.

The quantile is computed the way Prometheus computes it: difference two
cumulative histogram snapshots to get the counts in the window, find the
bucket holding the target rank, and interpolate linearly inside it. The
estimate is therefore bounded by the bucket edges, which is why the load
generator's buckets are dense around the sub-second region where the intents
sit.
"""
from __future__ import annotations

import dataclasses
import re
import time
import urllib.error
import urllib.request

_SAMPLE = re.compile(r'^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?P<labels>\{[^}]*\})?\s+(?P<value>\S+)')


def parse_text(body: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Parse the exposition format into {(name, sorted labels): value}."""
    out: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SAMPLE.match(line)
        if not match:
            continue
        labels: list[tuple[str, str]] = []
        raw = match.group("labels")
        if raw:
            for part in raw[1:-1].split(","):
                if "=" not in part:
                    continue
                key, _, value = part.partition("=")
                labels.append((key.strip(), value.strip().strip('"')))
        try:
            out[(match.group("name"), tuple(sorted(labels)))] = float(match.group("value"))
        except ValueError:
            continue
    return out


@dataclasses.dataclass(frozen=True)
class Snapshot:
    """One scrape: cumulative bucket counts, total count, and a timestamp."""

    monotonic: float
    buckets: tuple[tuple[float, float], ...]     # (upper bound, cumulative count)
    count: float
    total: float
    failures: float


def quantile(before: Snapshot, after: Snapshot, q: float) -> float | None:
    """Quantile over the requests that completed between two snapshots.

    Returns None when the window holds no completions, which is "not
    observed" rather than zero latency.
    """
    if not 0.0 < q < 1.0:
        raise ValueError("q must be between 0 and 1")
    observed = after.count - before.count
    if observed <= 0:
        return None
    was = dict(before.buckets)
    delta = [(edge, count - was.get(edge, 0.0)) for edge, count in after.buckets]
    delta.sort(key=lambda item: item[0])
    rank = q * observed
    lower_edge, lower_count = 0.0, 0.0
    for edge, cumulative in delta:
        if cumulative >= rank:
            if edge == float("inf"):
                return lower_edge
            width = cumulative - lower_count
            if width <= 0:
                return edge
            # Linear interpolation inside the bucket, as Prometheus does.
            return lower_edge + (edge - lower_edge) * (rank - lower_count) / width
        lower_edge, lower_count = edge, cumulative
    return lower_edge


class HistogramScraper:
    """Scrapes one Prometheus text endpoint and keeps a short history."""

    def __init__(
        self,
        url: str,
        service: str,
        histogram: str = "ecocontinuum_request_duration_seconds",
        counter: str = "ecocontinuum_requests_total",
        failures: str = "ecocontinuum_request_failures_total",
        timeout_seconds: float = 5.0,
        history_seconds: float = 300.0,
    ) -> None:
        self.url = url
        self.service = service
        self.histogram = histogram
        self.counter = counter
        self.failures = failures
        self.timeout_seconds = timeout_seconds
        self.history_seconds = history_seconds
        self._history: list[Snapshot] = []
        self.last_error: str | None = None

    def scrape(self) -> Snapshot | None:
        try:
            with urllib.request.urlopen(self.url, timeout=self.timeout_seconds) as response:
                body = response.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as exc:
            self.last_error = f"{self.url}: {exc}"
            return None
        self.last_error = None
        samples = parse_text(body)

        buckets = []
        for (name, labels), value in samples.items():
            if name != f"{self.histogram}_bucket":
                continue
            as_dict = dict(labels)
            if as_dict.get("service") not in (None, self.service):
                continue
            edge = as_dict.get("le")
            if edge is None:
                continue
            buckets.append((float("inf") if edge == "+Inf" else float(edge), value))

        def scalar(metric: str) -> float:
            for (name, labels), value in samples.items():
                if name == metric and dict(labels).get("service") in (None, self.service):
                    return value
            return 0.0

        snapshot = Snapshot(
            monotonic=time.monotonic(),
            buckets=tuple(sorted(buckets)),
            count=scalar(f"{self.histogram}_count"),
            total=scalar(self.counter),
            failures=scalar(self.failures),
        )
        self._history.append(snapshot)
        cutoff = snapshot.monotonic - self.history_seconds
        self._history = [s for s in self._history if s.monotonic >= cutoff]
        return snapshot

    def _at_or_before(self, monotonic: float) -> Snapshot | None:
        older = [s for s in self._history if s.monotonic <= monotonic]
        return older[-1] if older else (self._history[0] if self._history else None)

    def window(self, window_seconds: float) -> tuple[Snapshot, Snapshot] | None:
        """The oldest snapshot within the window, and the newest."""
        if len(self._history) < 2:
            return None
        newest = self._history[-1]
        oldest = self._at_or_before(newest.monotonic - window_seconds)
        if oldest is None or oldest is newest:
            return None
        return oldest, newest

    def p95(self, window_seconds: float) -> float | None:
        pair = self.window(window_seconds)
        return None if pair is None else quantile(pair[0], pair[1], 0.95)

    def completions(self, window_seconds: float) -> float | None:
        pair = self.window(window_seconds)
        return None if pair is None else pair[1].count - pair[0].count

    def request_rate(self, window_seconds: float) -> float | None:
        """Completed requests per second over the window."""
        pair = self.window(window_seconds)
        if pair is None:
            return None
        elapsed = pair[1].monotonic - pair[0].monotonic
        if elapsed <= 0:
            return None
        return (pair[1].total - pair[0].total) / elapsed

    def failure_rate(self, window_seconds: float) -> float | None:
        pair = self.window(window_seconds)
        if pair is None:
            return None
        elapsed = pair[1].monotonic - pair[0].monotonic
        if elapsed <= 0:
            return None
        return (pair[1].failures - pair[0].failures) / elapsed

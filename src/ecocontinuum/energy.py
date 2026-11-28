"""Energy measurement for the controller and, through Prometheus, the workers.

Two sources, kept apart on purpose.

*Controller*: RAPL CPU-package and DRAM counters plus `nvidia-smi` board power,
sampled locally in a background thread. This is the controller's own cost --
the standing power that dominates below 6.2 violations per minute, plus the
energy of each solve and each LLM call.

*Workers, at every site*: the RAPL exporter DaemonSet publishes cumulative
per-domain counters, which Prometheus scrapes. Each site runs its own K3s
cluster and its own Prometheus, so worker energy is read per site and never
inferred from the controller.

Two rules are enforced here rather than left to the caller, because getting
either wrong silently inflates every number downstream:

* Overlapping domains are never summed. A `core` sub-domain is contained in
  its `package`, so `total_joules` counts packages and DRAM only.
* RAPL counters wrap. A delta is computed against the domain's declared range,
  so a wrap reads as a small positive delta rather than a large negative one.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import os
import pathlib
import subprocess
import threading
import time

POWER_CAP = pathlib.Path("/sys/devices/virtual/powercap")
#: Domains contained inside another domain. Counting these as well as their
#: parent double-counts the same silicon.
CONTAINED_DOMAINS = ("core", "uncore")


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def counter_delta(before: float, after: float, maximum: float) -> float:
    """Energy between two cumulative readings, correcting one wrap."""
    if after >= before:
        return after - before
    if maximum <= 0:
        raise ValueError("counter range must be positive to resolve a wrap")
    return (maximum - before) + after


@dataclasses.dataclass(frozen=True)
class Domain:
    path: str
    name: str
    maximum_joules: float

    #: Unique aggregation key. The domain name alone is not unique: a
    #: two-socket host has a "core" child under each package, and energy
    #: aggregated by name would add the two together under one key. The label
    #: keeps the name as its prefix so the contained-domain test still works.
    label: str = ""

    @property
    def is_contained(self) -> bool:
        return self.name.startswith(CONTAINED_DOMAINS)

    @property
    def key(self) -> str:
        return self.label or self.name

    @property
    def readable(self) -> bool:
        """Can this process actually read the counter?

        `name` and `max_energy_range_uj` are world-readable while `energy_uj`
        is root-only on kernels carrying the PLATYPUS mitigation, so a domain
        can be discovered and still yield nothing.
        """
        try:
            pathlib.Path(self.path).read_text()
            return True
        except OSError:
            return False


@dataclasses.dataclass(frozen=True)
class EnergyWindow:
    """Energy measured over one interval, by source."""

    started_utc: str
    ended_utc: str
    elapsed_seconds: float
    #: Joules per RAPL domain name, contained domains included for the record
    #: but excluded from `total_joules`.
    rapl_joules: dict[str, float]
    gpu_joules: dict[str, float]
    contained_domains: tuple[str, ...] = ()

    @property
    def rapl_total_joules(self) -> float:
        return sum(
            j for name, j in self.rapl_joules.items()
            if not name.startswith(CONTAINED_DOMAINS)
        )

    @property
    def gpu_total_joules(self) -> float:
        return sum(self.gpu_joules.values())

    @property
    def total_joules(self) -> float:
        return self.rapl_total_joules + self.gpu_total_joules

    @property
    def average_watts(self) -> float:
        return self.total_joules / self.elapsed_seconds if self.elapsed_seconds else 0.0

    def to_dict(self) -> dict:
        data = dataclasses.asdict(self)
        data["rapl_total_joules"] = self.rapl_total_joules
        data["gpu_total_joules"] = self.gpu_total_joules
        data["total_joules"] = self.total_joules
        data["average_watts"] = self.average_watts
        return data


def discover_domains(root: pathlib.Path = POWER_CAP) -> tuple[Domain, ...]:
    """RAPL domains exposed by this host. Empty when powercap is unavailable.

    Two kinds of duplicate have to be removed here, because both of them
    inflate energy once the samples are aggregated.

    sysfs publishes `subsystem`, `driver` and `power` as symlinks pointing
    back into the device tree. Walking into them reaches the same `energy_uj`
    under hundreds of distinct paths, and summing per domain name then
    multiplies the host's real power by the number of paths. A live run
    reported 34.9 kW for a node drawing about 150 W.

    The `intel-rapl-mmio` subsystem exposes the same packages as `intel-rapl`
    through a different register interface. Counting both double-counts the
    silicon, so the mmio copy of a name already seen is dropped.
    """
    candidates: list[tuple[bool, str, Domain]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [
            d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))
        ]
        if "energy_uj" not in filenames:
            continue
        here = pathlib.Path(dirpath)
        name_path, range_path = here / "name", here / "max_energy_range_uj"
        if not name_path.exists() or not range_path.exists():
            continue
        # The subsystem is the component directly under the powercap root,
        # "intel-rapl" or "intel-rapl-mmio". Taken from the path structure
        # rather than by searching the whole path for "mmio", which would also
        # match an unrelated parent directory.
        try:
            subsystem = here.relative_to(root).parts[0]
        except (ValueError, IndexError):
            continue
        try:
            candidates.append((
                subsystem.endswith("-mmio"),
                str(here / "energy_uj"),
                Domain(
                    path=str(here / "energy_uj"),
                    name=name_path.read_text().strip(),
                    maximum_joules=float(range_path.read_text().strip()) / 1e6,
                    label="",
                ),
            ))
        except (OSError, ValueError):
            continue

    # Prefer the msr interface over mmio, then order by path for determinism.
    candidates.sort(key=lambda entry: (entry[0], entry[1]))
    found: list[Domain] = []
    seen_real: set[str] = set()
    seen_name: set[str] = set()
    for is_mmio, _path, domain in candidates:
        real = os.path.realpath(domain.path)
        if real in seen_real:
            continue
        if is_mmio and domain.name in seen_name:
            continue
        seen_real.add(real)
        seen_name.add(domain.name)
        # A repeated name is a real second domain (socket 1's "core"), so it
        # is kept, with the sysfs leaf appended to make the key unique.
        label = domain.name
        if any(d.name == domain.name for d in found):
            label = f"{domain.name}@{pathlib.Path(domain.path).parent.name}"
        found.append(dataclasses.replace(domain, label=label))
    return tuple(found)


class RaplUnreadable(RuntimeError):
    """Counters exist but cannot be read by this process."""


def read_rapl_joules(domains: tuple[Domain, ...],
                     strict: bool = False) -> dict[str, float]:
    """Current counter value per domain path, in joules.

    With `strict`, a domain that cannot be read raises instead of being
    skipped. Skipping silently is how a permission problem turns into a
    confident reading of 0 W, which is worse than an error because it looks
    like a measurement.
    """
    readings = {}
    unreadable = []
    for domain in domains:
        try:
            readings[domain.path] = float(
                pathlib.Path(domain.path).read_text().strip()
            ) / 1e6
        except (OSError, ValueError) as exc:
            unreadable.append(f"{domain.name} ({domain.path}): {exc}")
    if unreadable and strict:
        raise RaplUnreadable(
            "RAPL counters are present but unreadable by this user:\n  "
            + "\n  ".join(unreadable)
            + "\nOn kernels with the PLATYPUS mitigation energy_uj is root-only."
            "\nGrant read access, or run as root:"
            "\n  sudo chmod a+r /sys/class/powercap/intel-rapl/*/energy_uj"
            " /sys/class/powercap/intel-rapl/*/*/energy_uj"
        )
    return readings


def read_gpu_watts() -> dict[str, float]:
    """Board power per GPU. Empty when no NVIDIA GPU is present."""
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=uuid,power.draw",
             "--format=csv,noheader,nounits"],
            check=True, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    values = {}
    for line in result.stdout.splitlines():
        if "," not in line:
            continue
        uuid, power = (part.strip() for part in line.split(",", 1))
        try:
            values[uuid] = float(power)
        except ValueError:
            continue
    return values


class EnergySampler:
    """Samples controller RAPL and GPU power in the background.

    GPU energy is integrated from power samples because `nvidia-smi` exposes
    draw, not a counter; RAPL is differenced from its counters. Mixing the two
    is unavoidable, so the sample interval is recorded with every window.
    """

    def __init__(self, interval_seconds: float = 0.5,
                 domains: tuple[Domain, ...] | None = None) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        self.interval_seconds = interval_seconds
        self.domains = discover_domains() if domains is None else domains
        self._samples: list[dict] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def available(self) -> bool:
        """True only when something here can really be measured."""
        return bool(read_rapl_joules(self.domains)) or bool(read_gpu_watts())

    def unreadable_domains(self) -> tuple[Domain, ...]:
        """Discovered domains whose counter this process cannot read."""
        return tuple(d for d in self.domains if not d.readable)

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("sampler already started")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 5.0
        while not self._samples and time.monotonic() < deadline:
            time.sleep(0.01)

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(10.0, 2 * self.interval_seconds))
            self._thread = None
        self._sample()

    def mark(self) -> int:
        """Index of the newest sample, for opening a window."""
        self._sample()
        with self._lock:
            return len(self._samples) - 1

    def window_since(self, mark: int) -> EnergyWindow:
        """Energy from `mark` to now."""
        self._sample()
        with self._lock:
            samples = self._samples[mark:]
        return self._integrate(samples)

    # -- internals -------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            self._sample()
            self._stop.wait(self.interval_seconds)

    def _sample(self) -> None:
        sample = {
            "monotonic": time.monotonic(),
            "utc": utc_now(),
            "rapl": read_rapl_joules(self.domains),
            "gpu_watts": read_gpu_watts(),
        }
        with self._lock:
            self._samples.append(sample)

    def _integrate(self, samples: list[dict]) -> EnergyWindow:
        by_path = {d.path: d for d in self.domains}
        rapl: dict[str, float] = {}
        gpu: dict[str, float] = {}
        if len(samples) < 2:
            return EnergyWindow(
                started_utc=samples[0]["utc"] if samples else utc_now(),
                ended_utc=samples[-1]["utc"] if samples else utc_now(),
                elapsed_seconds=0.0, rapl_joules={}, gpu_joules={},
                contained_domains=tuple(
                    d.key for d in self.domains if d.is_contained),
            )
        for previous, current in zip(samples, samples[1:]):
            elapsed = current["monotonic"] - previous["monotonic"]
            for path, now_j in current["rapl"].items():
                was_j = previous["rapl"].get(path)
                domain = by_path.get(path)
                if was_j is None or domain is None:
                    continue
                rapl[domain.key] = rapl.get(domain.key, 0.0) + counter_delta(
                    was_j, now_j, domain.maximum_joules
                )
            for uuid, watts in current["gpu_watts"].items():
                previous_watts = previous["gpu_watts"].get(uuid, watts)
                gpu[uuid] = gpu.get(uuid, 0.0) + (previous_watts + watts) / 2 * elapsed
        return EnergyWindow(
            started_utc=samples[0]["utc"],
            ended_utc=samples[-1]["utc"],
            elapsed_seconds=samples[-1]["monotonic"] - samples[0]["monotonic"],
            rapl_joules=rapl,
            gpu_joules=gpu,
            contained_domains=tuple(d.key for d in self.domains if d.is_contained),
        )

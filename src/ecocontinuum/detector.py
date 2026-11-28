"""Violation detection over a sliding window.

A violation is not a single slow request. The detector evaluates P95 over a
window every tick and requires two consecutive windows above the intent before
declaring one, so a momentary spike does not trigger a recovery that costs
real carbon to perform.

Two rules keep the signal honest:

* A window holding fewer than `minimum_completions` requests cannot support a
  P95, so the window is widened up to `maximum_window_seconds`. If it still
  holds too few, the tick reports no observation rather than a quantile over
  four samples.
* Recovery is confirmed only after P95 stays below the intent for
  `recovery_hold_seconds`. Declaring recovery on the first good window would
  count a transient dip as a fix.

While a recovery is active the detector coalesces further violations for the
same service, because the design allows one active recovery at a time.
"""
from __future__ import annotations

import dataclasses
import enum


class Signal(str, enum.Enum):
    """What one tick concluded."""

    #: Not enough completed requests to support a P95.
    NO_OBSERVATION = "no_observation"
    HEALTHY = "healthy"
    #: Above the intent, but not yet for two consecutive windows.
    SUSPECTED = "suspected"
    #: Two consecutive windows above the intent: start a recovery.
    VIOLATION = "violation"
    #: A recovery is active; this observation is folded into it.
    COALESCED = "coalesced"
    #: Still above the intent, but the previous attempt failed and its backoff
    #: has not expired. No new recovery is started.
    BACKOFF = "backoff"
    #: P95 has been below the intent for the hold period.
    RECOVERED = "recovered"


@dataclasses.dataclass(frozen=True)
class DetectorConfig:
    threshold_seconds: float
    tick_seconds: float = 5.0
    window_seconds: int = 30
    maximum_window_seconds: int = 120
    minimum_completions: int = 20
    consecutive_windows: int = 2
    recovery_hold_seconds: float = 30.0
    #: How long to wait after an attempt that did not restore the intent
    #: before starting another one for the same service. Without it a cause
    #: the controller cannot fix is re-diagnosed every tick: a live run spent
    #: 10 LLM calls on 13 attempts at one violation episode, which is a
    #: property of the retry loop rather than of the violation.
    retry_backoff_seconds: float = 60.0

    def __post_init__(self) -> None:
        if self.threshold_seconds <= 0:
            raise ValueError("threshold_seconds must be positive")
        if self.window_seconds > self.maximum_window_seconds:
            raise ValueError("window_seconds cannot exceed maximum_window_seconds")
        if self.consecutive_windows < 1:
            raise ValueError("consecutive_windows must be at least 1")
        if self.retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds cannot be negative")


@dataclasses.dataclass(frozen=True)
class Observation:
    """One tick's conclusion, with the evidence behind it."""

    signal: Signal
    p95_seconds: float | None
    completions: float | None
    window_seconds: int
    consecutive_above: int
    elapsed_below_seconds: float

    @property
    def should_recover(self) -> bool:
        return self.signal is Signal.VIOLATION


class ViolationDetector:
    """Stateful detector for one service."""

    def __init__(self, config: DetectorConfig) -> None:
        self.config = config
        self._consecutive_above = 0
        self._below_since: float | None = None
        self._recovery_active = False
        self._backoff_until: float | None = None

    @property
    def recovery_active(self) -> bool:
        return self._recovery_active

    def widen_window(self, completions: float | None, window: int) -> int:
        """Next window to try when the current one holds too few requests."""
        if completions is None or completions >= self.config.minimum_completions:
            return window
        return min(window * 2, self.config.maximum_window_seconds)

    def observe(
        self,
        p95_seconds: float | None,
        completions: float | None,
        now_seconds: float,
        window_seconds: int | None = None,
    ) -> Observation:
        """Fold one tick into the detector's state."""
        window = window_seconds or self.config.window_seconds

        if p95_seconds is None or (
            completions is not None and completions < self.config.minimum_completions
            and window >= self.config.maximum_window_seconds
        ):
            # No usable quantile. State is left untouched: an unobservable
            # tick is not evidence of health and must not reset the counter.
            return Observation(Signal.NO_OBSERVATION, p95_seconds, completions,
                               window, self._consecutive_above, 0.0)

        above = p95_seconds > self.config.threshold_seconds

        if above:
            self._below_since = None
            if self._backoff_until is not None:
                if now_seconds < self._backoff_until:
                    # Hold the evidence rather than act on it. The counter is
                    # not advanced, so two fresh windows are needed once the
                    # backoff expires.
                    self._consecutive_above = 0
                    return Observation(Signal.BACKOFF, p95_seconds, completions,
                                       window, 0, 0.0)
                self._backoff_until = None
            self._consecutive_above += 1
            if self._recovery_active:
                return Observation(Signal.COALESCED, p95_seconds, completions, window,
                                   self._consecutive_above, 0.0)
            if self._consecutive_above >= self.config.consecutive_windows:
                self._recovery_active = True
                return Observation(Signal.VIOLATION, p95_seconds, completions, window,
                                   self._consecutive_above, 0.0)
            return Observation(Signal.SUSPECTED, p95_seconds, completions, window,
                               self._consecutive_above, 0.0)

        self._consecutive_above = 0
        # The service came back within the intent on its own, so there is
        # nothing left to back off from.
        self._backoff_until = None
        if self._below_since is None:
            self._below_since = now_seconds
        elapsed = now_seconds - self._below_since

        if self._recovery_active and elapsed >= self.config.recovery_hold_seconds:
            self._recovery_active = False
            return Observation(Signal.RECOVERED, p95_seconds, completions, window,
                               0, elapsed)
        if self._recovery_active:
            return Observation(Signal.COALESCED, p95_seconds, completions, window,
                               0, elapsed)
        return Observation(Signal.HEALTHY, p95_seconds, completions, window, 0, elapsed)

    def abandon_recovery(self, now_seconds: float | None = None) -> None:
        """Clear the active recovery after one that did not restore the intent.

        Called when a recovery ends unresolved, so the next violation starts a
        fresh one instead of being coalesced into a recovery that already
        finished. Pass the time the attempt ended to start the retry backoff;
        without it the same unfixable cause is re-diagnosed on the next tick.
        """
        self._recovery_active = False
        self._consecutive_above = 0
        self._below_since = None
        if now_seconds is not None and self.config.retry_backoff_seconds > 0:
            self._backoff_until = now_seconds + self.config.retry_backoff_seconds

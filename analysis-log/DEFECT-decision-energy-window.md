# The measured per-decision energy window is not a measurement yet

Date: 2026-11-29
Status: column removed from the evaluation report; raw records kept.

The `llm-arms-20261129T004706Z` run reported `measured J/decision` values of
65,820 to 655,834 J. A 1200 s run at the measured 156.45 W standing power
draws about 188 kJ in total, so a mean of 655 kJ per decision over eleven
decisions is not a measurement of anything. Two defects, both mine:

1. **The window is the wrong window.** `loop.py` opens it with
   `sampler.mark()` before `controller.recover(...)` and closes it after,
   so it spans the gate, the solve, the actuation and the verification
   polling -- 50 to 70 s of recovery, not the 0.9 s decision. Even with a
   correct counter it would measure the recovery, dominated by standing
   power, and could not be compared against `LLM_CALL_JOULES`, which is a
   marginal per-call figure.

2. **The counter correction fires when it should not.** Several reported
   values sit at or just above multiples of 262,143 J, the usual
   `max_energy_range_uj` of a RAPL package domain. `counter_delta` adds one
   full range whenever a reading decreases, so a domain whose counter is
   read non-monotonically -- or two sysfs paths resolving to one counter --
   produces a spurious wrap per sample pair.

Neither defect touches any number in the paper. Decision carbon there is
charged from the `LLM_CALL_JOULES = 1524` constant measured in the
characterization, and the capacity and crossover figures use measured gate
and solve *latencies*, not this window.

To fix, in this order: open the window inside `Controller` around the gate
and the solve only, subtract standing power to get the marginal energy of a
call, and make `counter_delta` require a plausible elapsed time before it
credits a wrap. Until then the raw `energy` records with `phase=decision`
remain in every run directory, unmodified, and nothing is reported from them.

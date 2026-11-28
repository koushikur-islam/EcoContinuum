# Initial worker profiling

This profiling stage compares the same synthetic FFmpeg computation on the
active workers; it is not an end-to-end scheduling or migration experiment.
The workload generates a 30-second `testsrc2` stream at 1280x720 and 30 fps,
encodes it with libx264 (`medium`, 4 threads), and discards the output. The
30-second input is processed as fast as the node can encode it; it does not
mean a 30-second wall-clock run. The Docker image is verified against the
configured image ID and is not pulled during measurement.

`scripts/run_worker_profiles.py` uses the configuration in
`config/worker-profile.example.json`, runs one trial at a time over SSH, and
randomizes worker order using the recorded seed. The worker runs `perf stat -a`
for the Docker invocation and records raw CPU-package and DRAM energy, elapsed
time, UTC timestamps, command, image ID, and failures. These are system-wide
counter readings, including idle activity and container startup, not energy
measured for the container alone. No idle subtraction is performed.

Run a new trial set from the Mac with access to the worker SSH aliases:

```sh
python3 scripts/run_worker_profiles.py --config config/worker-profile.example.json
```

Each attempt is retained under a new run directory. Read the run's configuration,
metadata, raw trial records, and logs before using the results. A profile is
not a video checkpoint, output-quality check, or real input-transfer test.

## Summarizing energy and carbon

For a completed run, write a new energy summary without modifying the raw data:

```sh
python3 scripts/summarize_worker_profiles.py RUN_DIRECTORY \
  --output RUN_DIRECTORY/analysis/worker-energy-summary.json
```

With separately collected Electricity Maps observations, use
`scripts/estimate_profile_carbon.py` to estimate carbon for CPU-package plus
DRAM energy. The script requires a matching site and zone, direct flow-traced
intensity, and a single timestamped grid interval covering the entire trial.
It reports unavailable results for missing coverage rather than extrapolating
or substituting zero. Electricity Maps describes each datapoint as covering the
period following its timestamp; see its [temporal-granularity documentation](https://app.electricitymaps.com/docs/concepts/temporal-granularity).

```sh
python3 scripts/estimate_profile_carbon.py RUN_DIRECTORY \
  --observations RUN_DIRECTORY/private-carbon/observations.jsonl \
  --site-mapping RUN_DIRECTORY/inputs/site-mapping.json \
  --output RUN_DIRECTORY/private-carbon/profile-carbon-estimates.json

python3 scripts/summarize_profile_carbon.py RUN_DIRECTORY/private-carbon/profile-carbon-estimates.json \
  --output RUN_DIRECTORY/private-carbon/profile-carbon-summary.json
```

The estimate uses the recorded regional signal and the measured CPU and DRAM
domains only. It excludes the controller, network, unmeasured node components,
facility energy, and embodied impacts. Its grid values may be estimated and
are subject to Electricity Maps terms. A single run and three repetitions do
not establish general scheduling or carbon savings.

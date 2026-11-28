# EcoContinuum

EcoContinuum is a two-site experimental adapter around the published LowCarb
scheduler. A dedicated controller chooses between one cloud worker and one edge
worker for a containerized job/service execution, then records the energy,
carbon, latency, and decision telemetry needed to evaluate that choice.

This repository contains only EcoContinuum code, configuration templates, and
experiment tooling. The downloaded LowCarb artifact stays external to the
repository so its provenance remains clear and no credentials, machine-specific
state, or raw measurements are committed.

## Current implementation order

1. Define common site, workload, and energy-accounting contracts.
2. Deploy a small worker service to each execution node and verify Docker job
   lifecycle events.
3. Add the controller, persistent invocation telemetry, and a transparent
   cloud-versus-edge baseline policy.
4. Replace estimates with validated IPMI energy measurements and per-site
   carbon-intensity traces.
5. Integrate LowCarb's policy behind the same controller interface, collect
   transitions, and only then enable DQN training.
6. Run repeatable experiments and compare fixed placement, carbon-minimum,
   LowCarb, and EcoContinuum policies.

The first code in this repository is intentionally measurement-oriented. We
will not deploy the reference artifact's supplied Docker Compose stack as-is:
it assumes local workers and does not represent a controller plus two remote
workers correctly.

See [the architecture and implementation plan](docs/architecture.md) and
[the safe site configuration template](config/sites.example.yaml).

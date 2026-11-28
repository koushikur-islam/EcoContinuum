# Electricity Maps integration

The collector requests the latest regional carbon-intensity observation from
the [Electricity Maps v5 API](https://app.electricitymaps.com/docs/reference/sustainability/carbon-intensity/actuals/latest).
It is a data-source building block; the scheduler is not yet implemented.
The site-to-zone mappings below were returned by coordinate lookups on 25
November 2026. They are regional proxies and do not independently verify each
facility's electricity supply.

## Access

1. Create an account in the [Electricity Maps portal](https://app.electricitymaps.com/)
   using an eligible institutional email and activate academic access if offered.
2. Locate your API key in the portal. Keep it private and do not paste it into
   a chat, source file, command-line argument, or repository.
3. In the terminal where you will run the collector, set the key as an
   environment variable. In macOS zsh, this reads the value without echoing it:

   ```zsh
   read -rs 'ELECTRICITY_MAPS_API_KEY?Electricity Maps API key: '
   export ELECTRICITY_MAPS_API_KEY
   printf '\n'
   ```

Academic access and data coverage depend on the account and zone. Electricity
Maps asks academic users to attribute its data and limits redistribution; see
the [academic access terms](https://help.electricitymaps.com/en/articles/13168512-academic-data-access-and-availability).

## Check access

From the repository root, this checks the publicly listed ERCOT zone. It does
**not** establish the exact electricity zone supplying a Chameleon node:

```sh
python3 scripts/collect_carbon_intensity.py --site ercot-check --zone US-TEX-ERCO
```

For site mapping, use the site's verified coordinates or confirmed zone. For
example, replace both placeholders with verified coordinates:

```sh
python3 scripts/collect_carbon_intensity.py --site tacc --lat LATITUDE --lon LONGITUDE
```

The [Chameleon resource discovery API](https://api.chameleoncloud.org/sites)
reported the following site-level coordinates on 25 November 2026. Use these
as lookup inputs, then retain the Electricity Maps zone returned by the API;
the lookup does not independently establish a facility's electricity supply.

| Site | Chameleon location | Latitude | Longitude | Status |
| --- | --- | ---: | ---: | --- |
| CHI@TACC | Austin, Texas | 30.390223 | -97.725630 | Active |
| CHI@UC | Argonne National Laboratory, Lemont, Illinois | 41.718002 | -87.982952 | Active |
| CHI@NCAR | Boulder, Colorado | 39.978300 | -105.275000 | Active |

The returned `zone` is the provider's regional mapping, not a direct facility
power measurement. Verify the mapping and coverage separately for TACC, UC,
and NCAR. Nodes assigned to the same site generally share the site's signal,
but their energy profiles can differ. Do not infer the zone of a worker from
the controller's IP address.

`config/site-mapping.json` records the resolved zones and current node names:
TACC maps to `US-TEX-ERCO`, UC to `US-MIDA-PJM`, and NCAR to
`US-NW-PSCO`. Use one API observation per site, not one per node. To collect
the active sites, run:

```sh
python3 scripts/collect_site_intensities.py
```

Use `--output runs/RUN_ID/private-carbon/observations.jsonl` to append
successful results locally. The output directory must already exist. An error
at one site does not replace its intensity with zero: other successful records
are retained and the command exits with a failure status. The scheduler does
not yet consume this configuration or these observations.

The command prints one JSON record with the observation time, retrieval time,
zone, value and accounting metadata. Use `--output PATH` to append it to a
local JSONL file; the parent directory must exist. For example, store licensed
observations under `runs/RUN_ID/private-carbon/`, which is ignored by Git.
Review the applicable Electricity Maps terms before sharing any data or
derived artifacts with unaffiliated reviewers. Retain approved records locally
for time-aligned experiments.

The default is flow-traced, `direct` emission factors and a maximum observation
age of 7200 seconds. These are explicit initial settings, not verified service
intervals; use `--emission-factor lifecycle` or change `--max-age-seconds` only
as part of a documented experiment. Lifecycle factors cover more of the
electricity supply chain; neither factor measures hardware embodied carbon.
The API timestamp can be the start of an aggregation interval, so the age
limit must reflect the zone's data granularity. Missing, stale, unsupported,
or inaccessible observations produce an error, not a zero-valued intensity.

To remove the key from the current shell after use:

```sh
unset ELECTRICITY_MAPS_API_KEY
```

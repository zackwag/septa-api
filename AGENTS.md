# AGENTS.md

## Project overview

Unofficial async Python API client for SEPTA, built on `aiohttp` and `gtfs-realtime-bindings`. Published to PyPI as `septa-api`; built for a Home Assistant integration.

## Setup

```sh
pip install .
pip install pytest pytest-asyncio
```

## Test

```sh
pytest
```

Config: `pyproject.toml` (`asyncio_mode = "auto"`). Requires Python >= 3.12. Tests use a fake session (`tests/conftest.py`) with payloads trimmed from real SEPTA responses; nothing hits the network.

## Repository structure

- `septa_api/client.py`: `SeptaClient` and response parsing
- `septa_api/models.py`: dataclasses returned by the client
- `septa_api/catalog.py` and `septa_api/catalog.json`: routes, directions, and stops from SEPTA's static GTFS
- `scripts/build_catalog.py`: regenerates `catalog.json` from a `septadev/GTFS` release
- `scripts/check_station_names.py`: checks every Regional Rail station against the live JSON API
- `.github/workflows/publish.yml`: publishes to PyPI on each release, then its `bump-ha-septa` job runs `.github/scripts/bump-ha-septa.sh` to open a `fix(deps): bump septa-api to X` PR on zackwag/ha-septa, whose exact pin in `manifest.json` is how a release reaches Home Assistant users; needs the `HA_SEPTA_TOKEN` secret (Contents and Pull requests write on ha-septa)
- `.github/workflows/update-catalog.yml`: daily job that opens a PR when SEPTA publishes a new GTFS release; run it by hand with a `tag` input to rebuild a specific release
- `scripts/check_alert_wording.py` and `.github/workflows/check-alert-wording.yml`: hourly check that fails when a live alert words a train cancellation in a way `cancelled_trains()` can't read

## SEPTA API quirks

- The JSON API (`www3.septa.org/api`) returns bad-parameter errors as HTTP 400 with `{"error": ...}` served as `text/html`.
- Timestamps have no offset; they're Eastern time.
- 998 and 999 minutes mean "delay unknown".
- The JSON API uses legacy Regional Rail station names; `_STATION_NAMES` in `client.py` maps catalog (GTFS) names to them. If `check_station_names.py` fails, add the new mismatch there.
- `BusSchedules` ignores the route parameter when that route doesn't serve the stop and returns every route at the stop.
- Broad Street and Market-Frankford Line GTFS-RT trip updates are generated from the timetable, not live tracking.
- Many rail cancellations exist only as alert text, matched by `_CANCELLED_RE` in `client.py`. When the alert-wording check fails, add the alert's header to `_RAIL_WORDING` in `tests/test_client.py` first, then adjust the regex.

## Commit and PR conventions

- Commit messages and PR titles must follow [Conventional Commits](https://www.conventionalcommits.org/), optionally with a scope, e.g. `fix(catalog): update to SEPTA GTFS v202611220`.
- This repo squash-merges pull requests only; the PR title becomes the final commit message on `main`.
- release-please manages `CHANGELOG.md` and the version; don't edit either by hand.

"""Build septa_api/catalog.json from SEPTA's static GTFS bundle.

Usage: python scripts/build_catalog.py <gtfs_public.zip> <release tag>

The bundle (https://github.com/septadev/GTFS/releases) is a zip holding
google_bus.zip and google_rail.zip. Only routes, directions, ordered stops per
direction, and stop names are kept: everything a config flow needs to pick a
route, direction, and stop, at a fraction of the bundle's size.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import zipfile
from pathlib import Path

FEEDS = {"bus": "google_bus.zip", "rail": "google_rail.zip"}
OUTPUT = Path(__file__).resolve().parent.parent / "septa_api" / "catalog.json"


def _rows(feed: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    with feed.open(name) as f:
        return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")))


def build(bundle: zipfile.ZipFile, version: str) -> dict:
    routes: list[dict] = []
    stops: dict[str, str] = {}
    for kind, inner in FEEDS.items():
        feed = zipfile.ZipFile(io.BytesIO(bundle.read(inner)))

        stop_ids: dict[tuple[str, int], list[tuple[int, str]]] = {}
        for row in _rows(feed, "route_stops.txt"):
            key = (row["route_id"], int(row["direction_id"]))
            stop_ids.setdefault(key, []).append((int(row["route_stop_sort_order"]), row["stop_id"]))

        directions: dict[str, dict[int, dict]] = {}
        # directions.txt is SEPTA-specific and repeats rows; first one wins.
        for row in _rows(feed, "directions.txt"):
            direction_id = int(row["direction_id"])
            directions.setdefault(row["route_id"], {}).setdefault(
                direction_id,
                {
                    "id": direction_id,
                    "name": row["direction"].strip(),
                    "destination": row["direction_destination"].strip(),
                    "stop_ids": [
                        s for _, s in sorted(stop_ids.get((row["route_id"], direction_id), []))
                    ],
                },
            )

        for row in _rows(feed, "routes.txt"):
            routes.append(
                {
                    "id": row["route_id"],
                    "short_name": row["route_short_name"],
                    "long_name": row["route_long_name"],
                    "route_type": int(row["route_type"]),
                    "feed": kind,
                    "directions": sorted(
                        directions.get(row["route_id"], {}).values(), key=lambda d: d["id"]
                    ),
                }
            )

        for row in _rows(feed, "stops.txt"):
            name = row["stop_name"].strip()
            if stops.get(row["stop_id"], name) != name:
                raise ValueError(f"stop_id {row['stop_id']} differs between bus and rail feeds")
            stops[row["stop_id"]] = name

    # route_stops.txt names some stops stops.txt doesn't have (shuttles, closed
    # stations); a stop without a name can't be offered to anyone, so drop it.
    for direction in (d for r in routes for d in r["directions"]):
        direction["stop_ids"] = [s for s in direction["stop_ids"] if s in stops]
    referenced = {s for r in routes for d in r["directions"] for s in d["stop_ids"]}
    return {
        "gtfs_version": version,
        "routes": routes,
        "stops": {k: v for k, v in sorted(stops.items()) if k in referenced},
    }


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    with zipfile.ZipFile(sys.argv[1]) as bundle:
        catalog = build(bundle, sys.argv[2])
    OUTPUT.write_text(json.dumps(catalog, separators=(",", ":"), ensure_ascii=False) + "\n")
    print(f"Wrote {len(catalog['routes'])} routes, {len(catalog['stops'])} stops to {OUTPUT}")


if __name__ == "__main__":
    main()

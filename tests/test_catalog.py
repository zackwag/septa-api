"""Tests for the bundled catalog and the script that builds it."""

from __future__ import annotations

import importlib.util
import io
import zipfile
from pathlib import Path

from septa_api import load_catalog

_spec = importlib.util.spec_from_file_location(
    "build_catalog", Path(__file__).parent.parent / "scripts" / "build_catalog.py"
)
build_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_catalog)


def test_bundled_catalog():
    catalog = load_catalog()

    assert catalog.gtfs_version.startswith("v")
    assert [(d.id, d.name) for d in catalog.routes["B1"].directions] == [
        (0, "Southbound"),
        (1, "Northbound"),
    ]
    assert catalog.routes["PAO"].feed == "rail"
    assert catalog.routes["L1"].feed == "bus"
    for route in catalog.routes.values():
        assert route.directions, route.id
        for direction in route.directions:
            assert all(s in catalog.stops for s in direction.stop_ids), route.id


def _feed(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


def test_build_catalog():
    bus = _feed(
        {
            "routes.txt": "route_id,route_short_name,route_long_name,route_type\n"
            "B1,B1,Broad Street Line Local,1\n",
            # SEPTA repeats rows in directions.txt.
            "directions.txt": "route_id,direction_id,direction,direction_destination\n"
            "B1,1,Northbound,Fern Rock TC\n"
            "B1,0,Southbound,NRG Station\n"
            "B1,1,Northbound,Fern Rock TC\n",
            "route_stops.txt": "route_id,direction_id,stop_id,route_stop_sort_order\n"
            "B1,1,20,2\n"
            "B1,1,10,1\n"
            "B1,1,999,3\n",
            "stops.txt": "﻿stop_id,stop_name\n10,Fern Rock TC\n20,Olney\n30,Unused\n",
        }
    )
    rail = _feed(
        {
            "routes.txt": "route_id,route_short_name,route_long_name,route_type\n"
            "PAO,PAO,Paoli/Thorndale Line,2\n",
            "directions.txt": "route_id,direction_id,direction,direction_destination\n"
            "PAO,0,Inbound,Center City Philadelphia\n",
            "route_stops.txt": "route_id,direction_id,stop_id,route_stop_sort_order\n"
            "PAO,0,90501,1\n",
            "stops.txt": "stop_id,stop_name\n90501,Thorndale\n",
        }
    )
    bundle = zipfile.ZipFile(io.BytesIO(_feed({"google_bus.zip": bus, "google_rail.zip": rail})))

    catalog = build_catalog.build(bundle, "v1")

    b1, pao = catalog["routes"]
    assert (b1["feed"], pao["feed"]) == ("bus", "rail")
    # Deduplicated, sorted by id, stops in order, unknown stop 999 dropped.
    assert b1["directions"] == [
        {"id": 0, "name": "Southbound", "destination": "NRG Station", "stop_ids": []},
        {"id": 1, "name": "Northbound", "destination": "Fern Rock TC", "stop_ids": ["10", "20"]},
    ]
    # Only stops some route uses are kept.
    assert catalog["stops"] == {"10": "Fern Rock TC", "20": "Olney", "90501": "Thorndale"}

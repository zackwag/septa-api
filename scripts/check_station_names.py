"""Check every Regional Rail station in the catalog against SEPTA's live JSON API.

Usage: python scripts/check_station_names.py

Exits non-zero listing the stations Arrivals or NextToArrive rejects; add those
to the name maps in septa_api/client.py. Makes ~2 requests per station (~300).
"""

from __future__ import annotations

import asyncio
import sys

import aiohttp

from septa_api import SeptaClient, SeptaRequestError, load_catalog


async def main() -> int:
    catalog = load_catalog()
    names = sorted(
        {
            catalog.stops[stop_id]
            for route in catalog.routes.values()
            if route.feed == "rail"
            for direction in route.directions
            for stop_id in direction.stop_ids
        }
    )
    rejected = []
    async with aiohttp.ClientSession() as session:
        client = SeptaClient(session)
        for name in names:
            other = "Temple University" if name == "Suburban Station" else "Suburban Station"
            for endpoint, call in (
                ("Arrivals", client.async_get_station_departures(name, 1)),
                ("NextToArrive", client.async_get_next_to_arrive(name, other, 1)),
            ):
                try:
                    await call
                except SeptaRequestError:
                    rejected.append(f"{endpoint}: {name}")
                await asyncio.sleep(0.2)  # be gentle with SEPTA
    print(f"Checked {len(names)} stations")
    for line in rejected:
        print(f"  rejected by {line}")
    return 1 if rejected else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

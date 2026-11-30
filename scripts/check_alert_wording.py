"""Check SEPTA's live alerts for rail cancellations in wording septa-api doesn't recognize.

Usage: python scripts/check_alert_wording.py

Prints every active alert that mentions a cancellation, so the run log keeps a
record of real wording, and exits non-zero if any names a train in wording
cancelled_trains() can't read. Add each such header to _RAIL_WORDING in
tests/test_client.py, then update the matcher in septa_api/client.py.
"""

from __future__ import annotations

import asyncio
import sys
from datetime import datetime

import aiohttp

from septa_api import TIMEZONE, SeptaClient, cancelled_trains, unmatched_cancellations


async def main() -> int:
    async with aiohttp.ClientSession() as session:
        alerts = await SeptaClient(session).async_get_alerts()
    now = datetime.now(TIMEZONE)
    active = [a for a in alerts if a.is_active(now)]

    for alert in active:
        if "cancel" in alert.header.lower() and not alert.header.startswith("Trip cancellation"):
            print(f"alert {alert.id}: {alert.header}")
    trains = cancelled_trains(active)
    print(f"Cancelled trains: {trains or 'none'}")

    unmatched = unmatched_cancellations(active)
    for alert in unmatched:
        # Shows as an annotation on the workflow run.
        print(f"::error title=Unrecognized cancellation wording::alert {alert.id}: {alert.header}")
    return 1 if unmatched else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

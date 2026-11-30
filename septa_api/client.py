"""Async client for SEPTA's real-time JSON API and GTFS-RT alert feeds."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import aiohttp
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2

from .exceptions import SeptaConnectionError, SeptaError, SeptaRequestError
from .models import Alert, Detour, StopDeparture, TrainDeparture, Trip, TripLeg, Vehicle

_LOGGER = logging.getLogger(__name__)

API_URL = "https://www3.septa.org/api"
ALERT_FEED_URLS = (
    "https://www3.septa.org/gtfsrt/septa-pa-us/Service/rtServiceAlerts.pb",
    "https://www3.septa.org/gtfsrt/septarail-pa-us/Service/rtServiceAlerts.pb",
)
TIMEZONE = ZoneInfo("America/New_York")
_TIMEOUT = aiohttp.ClientTimeout(total=30)

# The JSON API predates SEPTA's GTFS station names. These are the GTFS names
# (as in the catalog) it rejects, mapped to the legacy names it accepts.
# scripts/check_station_names.py verifies every catalog station against both.
_STATION_NAMES = {
    "9th St Lansdale": "9th St",
    "Airport Terminals C & D": "Airport Terminal C-D",
    "Airport Terminals E & F": "Airport Terminal E-F",
    "Chelten Av": "Chelten Avenue",
    "Chester Transit Center": "Chester TC",
    "Churchman's Crossing": "Churchmans Crossing",
    "Claymont Transit Center": "Claymont",
    "Delaware Valley University": "Delaware Valley College",
    "Eastwick": "Eastwick Station",
    "Elwyn": "Elwyn Station",
    "Fern Rock Transit Center": "Fern Rock TC",
    "Fernwood-Yeadon": "Fernwood",
    "Fort Washington": "Ft Washington",
    "Gray 30th St Station": "30th Street Station",
    "Highland Av": "Highland Ave",
    "Holmesburg Junction": "Holmesburg Jct",
    "Mount Airy": "Mt Airy",
    "Newark DE": "Newark",
    "Norristown Elm Street": "Elm St",
    "Norristown Transit Center": "Norristown TC",
    "North Broad": "North Broad St",
    "North Philadelphia Amtrak": "North Philadelphia",
    "North Philadelphia Septa": "North Philadelphia",
    "Queen Ln": "Queen Lane",
    "Richard Allen Ln": "Allen Lane",
    "Trenton Transit Center": "Trenton",
    "Washington Ln": "Washington Lane",
    "Wynnefield Av": "Wynnefield Avenue",
}
# Arrivals takes "Wayne" but not "Wayne Station"; NextToArrive is the reverse.
_NEXT_TO_ARRIVE_NAMES = {**_STATION_NAMES, "Wayne": "Wayne Station"}

# Rail GTFS trip IDs embed the train number after the route: LAN3508_20261019_...
_RAIL_TRIP_RE = re.compile(r"^[A-Z]+(\d+)_")
# Only train numbers before "is/are canceled" count, so "Train #1234 replaces
# canceled train #5678" doesn't flag 1234 and delay notices never match.
# "canceled to/from/between ..." cancels only part of the run.
_CANCELLED_RE = re.compile(
    r"\b(?:is|are)\s+cancell?ed\b(?P<partial>\s+(?:to|from|between)\b)?", re.IGNORECASE
)
# Train numbers are 3-4 digits; "on track #5" must not read as a train.
_TRAIN_NUMBER_RE = re.compile(r"#\s*(\d{3,4})\b")
_MENTIONS_CANCEL_RE = re.compile(r"cancel", re.IGNORECASE)
# Alert IDs already warned about, so a poll loop logs each one once.
_WARNED_ALERT_IDS: set[str] = set()

# The detour feed abbreviates directions; the catalog spells them out.
_DETOUR_DIRECTIONS = {
    "NB": "Northbound",
    "SB": "Southbound",
    "EB": "Eastbound",
    "WB": "Westbound",
    "INBOUND": "Inbound",
    "OUTBOUND": "Outbound",
    "LOOP": "Loop",
}

# SEPTA reports "delay unknown" as 998 or 999 minutes.
_UNKNOWN_DELAYS = {998, 999}
_DELAY_RE = re.compile(r"(-?\d+)\s*min", re.IGNORECASE)


class SeptaClient:
    """Client for SEPTA's public, unauthenticated APIs."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def async_get_alerts(self) -> list[Alert]:
        """Fetch service alerts for every mode (bus, trolley, subway, Regional Rail)."""
        feeds = await asyncio.gather(*(self._get(url) for url in ALERT_FEED_URLS))
        return [alert for feed in feeds for alert in _parse_alerts(feed)]

    async def async_get_stop_departures(
        self,
        stop_id: str,
        route_id: str,
        results: int = 20,
        cancelled_trip_ids: Collection[str] = (),
    ) -> list[StopDeparture]:
        """Fetch upcoming departures of one route from a bus, trolley, or subway stop.

        Times come from the timetable; trips with a live vehicle get its delay.
        SEPTA caps `results` at 20.

        The timetable includes trips SEPTA has cancelled. Pass the trip IDs of
        `NO_SERVICE` alerts from `async_get_alerts()` as `cancelled_trip_ids` to
        flag them as `cancelled`.
        """
        schedule, vehicles = await asyncio.gather(
            self._get_json(
                "BusSchedules/index.php", {"req1": stop_id, "req2": route_id, "req6": results}
            ),
            self.async_get_vehicles(route_id),
        )
        by_trip = {v.trip_id: v for v in vehicles}
        departures = []
        # SEPTA ignores req2 for a route that doesn't serve the stop and returns
        # every route there instead, so filter here.
        for row in schedule.get(route_id, []) if isinstance(schedule, dict) else []:
            vehicle = by_trip.get(row["trip_id"])
            departures.append(
                StopDeparture(
                    route_id=route_id,
                    direction_id=int(row["Direction"]),
                    trip_id=row["trip_id"],
                    destination=row["DirectionDesc"],
                    scheduled=datetime.strptime(row["DateCalender"], "%m/%d/%y %I:%M %p").replace(
                        tzinfo=TIMEZONE
                    ),
                    delay_minutes=vehicle.delay_minutes if vehicle else None,
                    vehicle_id=vehicle.vehicle_id if vehicle else None,
                    cancelled=row["trip_id"] in cancelled_trip_ids,
                )
            )
        return departures

    async def async_get_detours(self) -> list[Detour]:
        """Fetch every active bus and trolley detour, each with its direction.

        Detours also appear as `DETOUR` alerts, which have no direction; use
        `match_detours()` to pair the two.
        """
        data = await self._get_json("BusDetours/index.php", {})
        return [
            Detour(
                route_id=route["route_id"],
                direction=_DETOUR_DIRECTIONS.get(
                    (raw := info["route_direction"].strip()).upper(), raw.title()
                ),
                reason=info["reason"].strip(),
                start_location=_clean(info.get("start_location")),
                end_location=_clean(info.get("end_location")),
                start=_detour_time(info.get("start_date_time")),
                end=_detour_time(info.get("end_date_time")),
                message=" ".join((info.get("current_message") or "").split()),
            )
            for route in (data if isinstance(data, list) else [])
            for info in route.get("route_info") or []
        ]

    async def async_get_vehicles(self, route_id: str) -> list[Vehicle]:
        """Fetch live bus or trolley positions on a route. Subway lines have none."""
        data = await self._get_json("TransitView/index.php", {"route": route_id})
        # A route with no vehicles (or an unknown one) comes back as [].
        rows = data.get("bus", []) if isinstance(data, dict) else []
        return [
            Vehicle(
                vehicle_id=row["VehicleID"],
                route_id=row["route_id"],
                trip_id=row["trip"],
                direction=row["Direction"],
                destination=row["destination"],
                latitude=float(row["lat"]),
                longitude=float(row["lng"]),
                heading=float(row["heading"]) if row.get("heading") is not None else None,
                delay_minutes=_delay(row.get("late")),
                next_stop_id=row.get("next_stop_id") or None,
                next_stop_name=row.get("next_stop_name") or None,
                seat_availability=row.get("estimated_seat_availability") or None,
                updated=datetime.fromtimestamp(row["timestamp"], TIMEZONE)
                if row.get("timestamp")
                else None,
            )
            for row in rows
        ]

    async def async_get_station_departures(
        self,
        station: str,
        results: int = 5,
        cancelled_trains: Mapping[str, str | None] | None = None,
    ) -> list[TrainDeparture]:
        """Fetch a Regional Rail station's live departure board, `results` per direction.

        `station` is a catalog (GTFS) stop name. Station names in the result
        (`origin`, `destination`, `next_station`) are SEPTA's legacy names.
        Pass `cancelled_trains(alerts)` as `cancelled_trains` to flag cancelled
        trains.
        """
        data = await self._get_json(
            "Arrivals/index.php",
            {"station": _STATION_NAMES.get(station, station), "results": results},
        )
        # {"<Station> Departures: <timestamp>": [{"Northbound": [...]}, {"Southbound": [...]}]}
        rows = [
            row
            for board in (data.values() if isinstance(data, dict) else [])
            for group in board
            if isinstance(group, dict)
            for trains in group.values()
            for row in trains
        ]
        return [
            TrainDeparture(
                train_id=row["train_id"],
                line=row["line"],
                direction=row["direction"],
                origin=row["origin"],
                destination=row["destination"],
                next_station=row.get("next_station") or None,
                service_type=row["service_type"],
                status=row["status"],
                delay_minutes=_delay(row["status"]),
                scheduled_time=_board_time(row["sched_time"]),
                depart_time=_board_time(row["depart_time"]),
                track=row.get("track") or None,
                track_change=row.get("track_change") or None,
                platform=row.get("platform") or None,
                platform_change=row.get("platform_change") or None,
                **_cancellation(row["train_id"], cancelled_trains or {}),
            )
            for row in rows
        ]

    async def async_get_next_to_arrive(
        self,
        origin: str,
        destination: str,
        results: int = 5,
        cancelled_trains: Mapping[str, str | None] | None = None,
    ) -> list[Trip]:
        """Fetch the next Regional Rail trips from `origin` to `destination`.

        Both are catalog (GTFS) stop names; `connection_station` in the result
        is a legacy name. SEPTA lists cancelled trains as on time; pass
        `cancelled_trains(alerts)` as `cancelled_trains` to flag them.
        """
        data = await self._get_json(
            "NextToArrive/index.php",
            {
                "req1": _NEXT_TO_ARRIVE_NAMES.get(origin, origin),
                "req2": _NEXT_TO_ARRIVE_NAMES.get(destination, destination),
                "req3": results,
            },
        )
        now = datetime.now(TIMEZONE)
        return [_parse_trip(row, now, cancelled_trains or {}) for row in data]

    async def _get_json(self, path: str, params: dict[str, Any]) -> Any:
        body = await self._get(f"{API_URL}/{path}", params)
        try:
            return json.loads(body)
        except ValueError as err:
            raise SeptaError(f"Invalid JSON from {path}") from err

    async def _get(self, url: str, params: dict[str, Any] | None = None) -> bytes:
        try:
            async with self._session.get(url, params=params, timeout=_TIMEOUT) as resp:
                body = await resp.read()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as err:
            raise SeptaConnectionError(f"Error requesting {url}: {err}") from err
        # SEPTA reports bad parameters as a 400 with {"error": "..."}, served as text/html.
        if status == 400:
            raise SeptaRequestError(_error_message(body))
        if status >= 400:
            raise SeptaConnectionError(f"HTTP {status} from {url}")
        return body


def _error_message(body: bytes) -> str:
    try:
        return str(json.loads(body)["error"])
    except (ValueError, KeyError, TypeError):
        return body.decode(errors="replace")[:200]


def _delay(value: Any) -> int | None:
    """Minutes late from an int or text like `5 min`, `2 mins`, `On Time`."""
    if isinstance(value, int):
        minutes = value
    elif isinstance(value, str) and value.strip().lower() == "on time":
        return 0
    elif isinstance(value, str) and (match := _DELAY_RE.search(value)):
        minutes = int(match.group(1))
    else:
        return None
    return None if minutes in _UNKNOWN_DELAYS else minutes


def _board_time(value: str) -> datetime:
    """Parse Arrivals' `2026-11-30 07:02:00.000` (Eastern, no offset)."""
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=TIMEZONE)


def _time_near(value: str, ref: datetime) -> datetime:
    """Resolve a dateless time like `7:05AM` to the occurrence closest to `ref`.

    NextToArrive sends times without dates; near midnight the closest occurrence
    may be on the day before or after `ref`.
    """
    clock = datetime.strptime(value.strip().upper(), "%I:%M%p").time()  # noqa: DTZ007 (time only)
    candidates = (
        datetime.combine(ref.date() + timedelta(days=offset), clock, tzinfo=TIMEZONE)
        for offset in (-1, 0, 1)
    )
    return min(candidates, key=lambda c: abs(c - ref))


def _clean(value: str | None) -> str | None:
    """Collapse SEPTA's doubled spaces; None for blank."""
    if not value:
        return None
    return " ".join(value.split()) or None


def _detour_time(value: str | None) -> datetime | None:
    """Parse the detour feed's `11/30/2026  12:19 PM` (Eastern, no offset)."""
    if not (value := _clean(value)):
        return None
    return datetime.strptime(value, "%m/%d/%Y %I:%M %p").replace(tzinfo=TIMEZONE)


def match_detours(alerts: Iterable[Alert], detours: Iterable[Detour]) -> dict[str, list[Detour]]:
    """Pair `DETOUR` alerts with the detours they describe, by alert ID.

    An alert and a detour match on route, reason (the alert's header), and
    start time. When SEPTA detours both directions with the same reason and
    time, the alert matches both, so it still reaches each direction. Alerts
    with no match are left out; treat them as affecting every direction.
    """
    by_key: dict[tuple[str, str, datetime], list[Detour]] = {}
    for detour in detours:
        if detour.start:
            by_key.setdefault((detour.route_id, detour.reason.casefold(), detour.start), []).append(
                detour
            )
    matches: dict[str, list[Detour]] = {}
    for alert in alerts:
        if alert.effect != "DETOUR":
            continue
        found = [
            detour
            for route_id in sorted(alert.route_ids)
            for start, _ in alert.active_periods
            if start
            for detour in by_key.get((route_id, alert.header.strip().casefold(), start), [])
        ]
        if found:
            matches[alert.id] = list(dict.fromkeys(found))
    return matches


def _parse_trip(
    row: dict[str, Any], now: datetime, cancelled_trains: Mapping[str, str | None]
) -> Trip:
    departs = _time_near(row["orig_departure_time"], now)
    legs = [
        TripLeg(
            train_id=row["orig_train"],
            line=row["orig_line"],
            departs=departs,
            arrives=_time_near(row["orig_arrival_time"], departs),
            delay_minutes=_delay(row.get("orig_delay")),
            **_cancellation(row["orig_train"], cancelled_trains),
        )
    ]
    if row.get("term_train"):
        term_departs = _time_near(row["term_depart_time"], legs[0].arrives)
        legs.append(
            TripLeg(
                train_id=row["term_train"],
                line=row["term_line"],
                departs=term_departs,
                arrives=_time_near(row["term_arrival_time"], term_departs),
                delay_minutes=_delay(row.get("term_delay")),
                **_cancellation(row["term_train"], cancelled_trains),
            )
        )
    return Trip(legs=tuple(legs), connection_station=row.get("Connection") or None)


def _cancellation(train_id: str, cancelled_trains: Mapping[str, str | None]) -> dict[str, Any]:
    if train_id not in cancelled_trains:
        return {"cancelled": False, "cancellation_note": None}
    note = cancelled_trains[train_id]
    return {"cancelled": note is None, "cancellation_note": note}


def cancelled_trains(alerts: Iterable[Alert]) -> dict[str, str | None]:
    """Regional Rail trains that alerts say are cancelled, by train number (as in `train_id`).

    The value is None when the whole train is cancelled. When only part of its
    run is ("... is canceled to Suburban Station"), the value is the alert's
    text instead: which stations that covers can't be matched reliably, so the
    rail methods note it rather than flag the train `cancelled` everywhere.

    SEPTA reports rail cancellations two ways: `NO_SERVICE` alerts naming a GTFS
    trip ID like `LAN3508_20261019_SID189798` (train 3508), and text-only alerts
    like "Inbound train #5319, scheduled to depart ... is canceled ...". Filter
    `alerts` by `is_active()` first so an expired text alert doesn't flag the
    same train number on a later day.

    The text match follows SEPTA's known wording. An alert that names a train
    and mentions a cancellation but doesn't match is logged as a warning (once
    per alert) instead of being silently ignored; see unmatched_cancellations().
    """
    alerts = list(alerts)  # read twice below; a generator would be empty the second time
    trains: dict[str, str | None] = {}

    def add(train: str, note: str | None) -> None:
        # A whole-train cancellation outranks a partial one for the same train.
        if note is None:
            trains[train] = None
        else:
            trains.setdefault(train, note)

    for alert in alerts:
        if alert.effect == "NO_SERVICE":
            for trip_id in alert.trip_ids:
                if trip := _RAIL_TRIP_RE.match(trip_id):
                    add(trip.group(1), None)
        if cancelled := _CANCELLED_RE.search(alert.header):
            note = alert.header if cancelled.group("partial") else None
            for train in _TRAIN_NUMBER_RE.findall(alert.header[: cancelled.start()]):
                add(train, note)
    for alert in unmatched_cancellations(alerts):
        if alert.id not in _WARNED_ALERT_IDS:
            _WARNED_ALERT_IDS.add(alert.id)
            _LOGGER.warning(
                "Rail alert %s looks like a train cancellation in wording septa-api "
                "doesn't recognize, so it isn't flagged: %s",
                alert.id,
                alert.header,
            )
    return trains


def unmatched_cancellations(alerts: Iterable[Alert]) -> list[Alert]:
    """Alerts that name a train and mention a cancellation, but in unrecognized wording.

    These are what `cancelled_trains()` can't read: a sign SEPTA changed how it
    words cancellations. Not every one is a missed cancellation ("Train #1234
    replaces canceled train #5678" correctly flags nothing), but each deserves a
    look and a test case.
    """
    return [
        alert
        for alert in alerts
        if _MENTIONS_CANCEL_RE.search(alert.header)
        and _TRAIN_NUMBER_RE.search(alert.header)
        and not (
            (cancelled := _CANCELLED_RE.search(alert.header))
            and _TRAIN_NUMBER_RE.search(alert.header[: cancelled.start()])
        )
    ]


def _parse_alerts(body: bytes) -> list[Alert]:
    feed = gtfs_realtime_pb2.FeedMessage()
    try:
        feed.ParseFromString(body)
    except DecodeError as err:
        raise SeptaError("Invalid GTFS-RT alert feed") from err

    def text(translated: gtfs_realtime_pb2.TranslatedString) -> str:
        return translated.translation[0].text.strip() if translated.translation else ""

    def timestamp(value: int) -> datetime | None:
        return datetime.fromtimestamp(value, TIMEZONE) if value else None

    pb_alert = gtfs_realtime_pb2.Alert
    return [
        Alert(
            id=entity.id,
            route_ids=frozenset(i.route_id for i in entity.alert.informed_entity if i.route_id),
            trip_ids=frozenset(
                i.trip.trip_id for i in entity.alert.informed_entity if i.trip.trip_id
            ),
            cause=pb_alert.Cause.Name(entity.alert.cause),
            effect=pb_alert.Effect.Name(entity.alert.effect),
            severity=pb_alert.SeverityLevel.Name(entity.alert.severity_level),
            header=text(entity.alert.header_text),
            description=text(entity.alert.description_text),
            url=text(entity.alert.url) or None,
            active_periods=tuple(
                (timestamp(p.start), timestamp(p.end)) for p in entity.alert.active_period
            ),
        )
        for entity in feed.entity
        if entity.HasField("alert") and not entity.is_deleted
    ]

"""Data models for the SEPTA API client."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class Alert:
    """A GTFS-RT service alert.

    Route-level alerts name `route_ids` (static GTFS IDs like `L1`, `17`, `PAO`)
    and apply to both directions. Trip cancellations name only `trip_ids`.
    `cause`, `effect`, and `severity` are GTFS-RT enum names, e.g.
    `MAINTENANCE`, `NO_SERVICE`, `SEVERE`.
    """

    id: str
    route_ids: frozenset[str]
    trip_ids: frozenset[str]
    cause: str
    effect: str
    severity: str
    header: str
    description: str
    url: str | None
    active_periods: tuple[tuple[datetime | None, datetime | None], ...]

    def is_active(self, at: datetime) -> bool:
        """Whether the alert is in effect at `at`. No periods means always."""
        if not self.active_periods:
            return True
        return any(
            (start is None or start <= at) and (end is None or at < end)
            for start, end in self.active_periods
        )


@dataclass(frozen=True)
class StopDeparture:
    """A scheduled departure from a bus, trolley, or subway stop.

    `delay_minutes` is None when no live vehicle is tracking the trip, which is
    always the case for the Broad Street and Market-Frankford Lines: the time
    is then the timetable, not a prediction.

    `cancelled` is True when the trip ID was among the `cancelled_trip_ids`
    passed to `async_get_stop_departures()`. The timetable still lists
    cancelled trips, so without that they look like any other scheduled trip.
    """

    route_id: str
    direction_id: int
    trip_id: str
    destination: str
    scheduled: datetime
    delay_minutes: int | None
    vehicle_id: str | None
    cancelled: bool = False

    @property
    def realtime(self) -> bool:
        """Whether a live vehicle is reporting this trip's delay."""
        return self.delay_minutes is not None

    @property
    def expected(self) -> datetime:
        """Scheduled time plus the live delay, if any."""
        return self.scheduled + timedelta(minutes=self.delay_minutes or 0)


@dataclass(frozen=True)
class Vehicle:
    """A live bus or trolley position from TransitView.

    `direction` is SEPTA's label (e.g. `Northbound`) and matches the catalog's
    direction names case-insensitively.
    """

    vehicle_id: str
    route_id: str
    trip_id: str
    direction: str
    destination: str
    latitude: float
    longitude: float
    heading: float | None
    delay_minutes: int | None
    next_stop_id: str | None
    next_stop_name: str | None
    seat_availability: str | None
    updated: datetime | None


@dataclass(frozen=True)
class TrainDeparture:
    """A Regional Rail departure from a station's live departure board.

    `direction` is `N` or `S` (SEPTA's through-Center-City convention, not
    inbound/outbound). `status` is SEPTA's raw text, e.g. `On Time`, `5 min`.

    `cancelled` and `cancellation_note` come from the `cancelled_trains` passed
    to `async_get_station_departures()`; SEPTA's board doesn't say. A train
    cancelled for only part of its run isn't `cancelled`; `cancellation_note`
    carries the alert text instead.
    """

    train_id: str
    line: str
    direction: str
    origin: str
    destination: str
    next_station: str | None
    service_type: str
    status: str
    delay_minutes: int | None
    scheduled_time: datetime
    depart_time: datetime
    track: str | None
    track_change: str | None
    platform: str | None
    platform_change: str | None
    cancelled: bool = False
    cancellation_note: str | None = None


@dataclass(frozen=True)
class TripLeg:
    """One train in a NextToArrive trip.

    `cancelled` and `cancellation_note` come from the `cancelled_trains` passed
    to `async_get_next_to_arrive()`; SEPTA lists cancelled trains as on time.
    A train cancelled for only part of its run isn't `cancelled`;
    `cancellation_note` carries the alert text instead.
    """

    train_id: str
    line: str
    departs: datetime
    arrives: datetime
    delay_minutes: int | None
    cancelled: bool = False
    cancellation_note: str | None = None


@dataclass(frozen=True)
class Trip:
    """A live Regional Rail trip between two stations, with up to one transfer."""

    legs: tuple[TripLeg, ...]
    connection_station: str | None


@dataclass(frozen=True)
class Detour:
    """A bus or trolley detour from SEPTA's detour feed.

    Unlike alerts, detours have a direction: `direction` uses the catalog's
    direction names (`Northbound`, `Southbound`, `Eastbound`, `Westbound`,
    `Inbound`, `Loop`). `start_location` and `end_location` are the
    intersections the detour runs between, as SEPTA writes them.
    """

    route_id: str
    direction: str
    reason: str
    start_location: str | None
    end_location: str | None
    start: datetime | None
    end: datetime | None
    message: str

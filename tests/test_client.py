"""Tests for SeptaClient against trimmed real SEPTA responses."""

from __future__ import annotations

from datetime import datetime

import aiohttp
import pytest
from google.transit import gtfs_realtime_pb2

from septa_api import (
    TIMEZONE,
    Alert,
    SeptaClient,
    SeptaConnectionError,
    SeptaError,
    SeptaRequestError,
    cancelled_trains,
    unmatched_cancellations,
)
from septa_api import client as client_module
from septa_api.client import ALERT_FEED_URLS, _parse_trip, _time_near, match_detours


def _at(*args: int) -> datetime:
    return datetime(*args, tzinfo=TIMEZONE)


def _train(**overrides: object) -> dict:
    row = {
        "direction": "N",
        "path": "R5N",
        "train_id": "5780",
        "origin": "Malvern",
        "destination": "Temple U",
        "line": "Paoli/Thorndale",
        "status": "12 min",
        "service_type": "LOCAL",
        "next_station": "Wynnewood",
        "sched_time": "2026-11-30 07:02:00.000",
        "depart_time": "2026-11-30 07:03:00.000",
        "track": "1",
        "track_change": None,
        "platform": "B",
        "platform_change": None,
    }
    return row | overrides


def _vehicle(**overrides: object) -> dict:
    row = {
        "lat": "39.926705",
        "lng": "-75.178986",
        "label": "7479",
        "route_id": "17",
        "trip": "993240",
        "VehicleID": "7479",
        "BlockID": "7301",
        "Direction": "Northbound",
        "destination": "2nd-Market",
        "heading": 9.3,
        "late": 2,
        "next_stop_id": "21296",
        "next_stop_name": "20th St & McKean St",
        "next_stop_sequence": 9,
        "estimated_seat_availability": "EMPTY",
        "Offset": 2,
        "Offset_sec": "120",
        "timestamp": 1796039460,
    }
    return row | overrides


def _scheduled(trip_id: str, when: str, route: str = "17") -> dict:
    return {
        "StopName": "JFK Blvd & 15th St",
        "Route": route,
        "trip_id": trip_id,
        "date": "7:58a",
        "day": "Mon",
        "Direction": "1",
        "DateCalender": when,
        "DirectionDesc": "20th-Johnston",
    }


class TestStationDepartures:
    async def test_flattens_both_directions(self, session):
        session.add(
            "Arrivals/index.php",
            {
                "30th Street Station Departures: November 30, 2026, 11:51 am": [
                    {"Northbound": [_train(), _train(train_id="408", status="On Time")]},
                    {"Southbound": [_train(direction="S", train_id="9411", status="999 min")]},
                ]
            },
        )
        departures = await SeptaClient(session).async_get_station_departures("Gray 30th St Station")

        assert [(d.train_id, d.direction, d.delay_minutes) for d in departures] == [
            ("5780", "N", 12),
            ("408", "N", 0),
            ("9411", "S", None),
        ]
        first = departures[0]
        assert first.scheduled_time == _at(2026, 11, 30, 7, 2)
        assert first.depart_time == _at(2026, 11, 30, 7, 3)
        assert (first.track, first.track_change, first.platform) == ("1", None, "B")

    async def test_translates_gtfs_station_name(self, session):
        session.add("Arrivals/index.php", {"x": []})
        await SeptaClient(session).async_get_station_departures("Gray 30th St Station", 3)
        assert session.params_for("Arrivals/index.php") == {
            "station": "30th Street Station",
            "results": 3,
        }

    async def test_flags_cancelled_trains(self, session):
        session.add(
            "Arrivals/index.php",
            {"Doylestown Departures: ...": [{"Southbound": [_train(train_id="5319"), _train()]}]},
        )
        departures = await SeptaClient(session).async_get_station_departures(
            "Doylestown", cancelled_trains={"5319": None, "5780": "Canceled to Suburban Station"}
        )
        assert [(d.train_id, d.cancelled, d.cancellation_note) for d in departures] == [
            ("5319", True, None),
            ("5780", False, "Canceled to Suburban Station"),
        ]

    async def test_empty_board(self, session):
        session.add("Arrivals/index.php", {"Wayne Departures: ...": [{"Northbound": []}, {}]})
        assert await SeptaClient(session).async_get_station_departures("Wayne") == []


class TestNextToArrive:
    async def test_connection_trip(self, session):
        session.add(
            "NextToArrive/index.php",
            [
                {
                    "orig_train": "6583",
                    "orig_line": "Lansdale/Doylestown",
                    "orig_departure_time": "7:00AM",
                    "orig_arrival_time": "8:17AM",
                    "orig_delay": "On time",
                    "term_train": "9719",
                    "term_line": "Trenton",
                    "term_depart_time": "8:40AM",
                    "term_arrival_time": "9:39AM",
                    "Connection": "Suburban Station",
                    "term_delay": "3 mins",
                    "isdirect": "false",
                }
            ],
        )
        trips = await SeptaClient(session).async_get_next_to_arrive(
            "Doylestown", "Wayne", cancelled_trains={"9719": None}
        )

        assert session.params_for("NextToArrive/index.php") == {
            "req1": "Doylestown",
            "req2": "Wayne Station",
            "req3": 5,
        }
        (trip,) = trips
        assert trip.connection_station == "Suburban Station"
        assert [(leg.train_id, leg.delay_minutes, leg.cancelled) for leg in trip.legs] == [
            ("6583", 0, False),
            ("9719", 3, True),
        ]
        assert trip.legs[1].departs.time().isoformat() == "08:40:00"

    def test_direct_trip_crossing_midnight(self):
        row = {
            "orig_train": "408",
            "orig_line": "Warminster",
            "orig_departure_time": "11:50PM",
            "orig_arrival_time": "12:20AM",
            "orig_delay": "999 mins",
            "isdirect": "true",
        }
        (leg,) = _parse_trip(row, _at(2026, 11, 30, 23, 40), {}).legs
        assert leg.departs == _at(2026, 11, 30, 23, 50)
        assert leg.arrives == _at(2026, 12, 1, 0, 20)
        assert leg.delay_minutes is None

    @pytest.mark.parametrize(
        ("text", "ref", "expected"),
        [
            ("7:05AM", _at(2026, 11, 30, 6, 0), _at(2026, 11, 30, 7, 5)),
            ("12:10AM", _at(2026, 11, 30, 23, 50), _at(2026, 12, 1, 0, 10)),
            # A late train still listed just after midnight belongs to yesterday.
            ("11:55PM", _at(2026, 12, 1, 0, 5), _at(2026, 11, 30, 23, 55)),
        ],
    )
    def test_time_near(self, text, ref, expected):
        assert _time_near(text, ref) == expected


def _rail_alert(
    header: str, effect: str = "UNKNOWN_EFFECT", trip_ids=(), alert_id: str = "1"
) -> Alert:
    return Alert(
        id=alert_id,
        route_ids=frozenset() if trip_ids else frozenset({"LAN"}),
        trip_ids=frozenset(trip_ids),
        cause="OTHER_CAUSE",
        effect=effect,
        severity="SEVERE",
        header=header,
        description=header,
        url=None,
        active_periods=(),
    )


_PARTIAL = "partial"  # expected value: the alert's own header

# Real SEPTA Regional Rail wording, with where and when it was published.
# Add every new wording the alert-wording check turns up here.
_RAIL_WORDING = [
    # Rail GTFS-RT feed, 2026-11-30. The "a.m." must not cut the match short.
    (
        (
            "Inbound train #5319, scheduled to depart Doylestown Station at 9:17 a.m., "
            "is canceled to Suburban Station due to earlier mechanical issues."
        ),
        {"5319": _PARTIAL},
    ),
    (
        (
            "Outbound train #2512 is experiencing delays of up to 20 minutes due to "
            "earlier mechanical issues."
        ),
        {},
    ),
    ("Outbound Platform Boarding, Train #207, Norristown Transit Center", {}),
    # SEPTA on X, quoted by NBC Philadelphia, 2025-11-13.
    (
        (
            "Airport: Inbound train #402, scheduled to depart the Airport at 5:07 a.m., "
            "is canceled due to earlier signal issues."
        ),
        {"402": None},
    ),
    # SEPTA's cancellations as listed by Fox29, 2020-03-16.
    ("Inbound train #344, scheduled to depart Elwyn at 8:31 a.m., is canceled.", {"344": None}),
    ("Train #2301 scheduled to leave Elm Street at 6:49 AM, is canceled.", {"2301": None}),
    (
        (
            "Train #516 scheduled to leave Suburban Station at 6:30 AM, train #511 scheduled "
            "to leave Doylestown at 6:30 AM, train #515 scheduled to leave Lansdale at 7:44 AM, "
            "are canceled."
        ),
        {"516": None, "511": None, "515": None},
    ),
    # Not a cancellation, and "#5" is a track, not a train.
    ("Outbound train #515 will originate from Suburban Station on track #5.", {}),
]


class TestCancelledTrains:
    @pytest.mark.parametrize(("header", "expected"), _RAIL_WORDING)
    def test_real_wording(self, header, expected):
        alerts = [_rail_alert(header)]
        assert cancelled_trains(alerts) == {
            train: header if note == _PARTIAL else note for train, note in expected.items()
        }
        assert unmatched_cancellations(alerts) == []

    def test_structured_trip_alerts(self):
        alerts = [
            _rail_alert(
                "Trip cancellation for trip LAN3508_20261019_SID189798.",
                effect="NO_SERVICE",
                trip_ids={"LAN3508_20261019_SID189798"},
            ),
            # Bus trip cancellations use numeric trip IDs and aren't trains.
            _rail_alert("Trip cancellation for trip 870680.", "NO_SERVICE", {"870680"}),
        ]
        assert cancelled_trains(alerts) == {"3508": None}

    def test_only_trains_before_cancelled_count(self):
        alerts = [
            _rail_alert("Trains #1234 and #5678 are cancelled due to a crew shortage."),
            _rail_alert("Train #4321 on track #5 is canceled and will be replaced by train #8765."),
        ]
        assert cancelled_trains(iter(alerts)) == {"1234": None, "5678": None, "4321": None}

    @pytest.mark.parametrize("order", [1, -1])
    def test_whole_train_outranks_partial(self, order):
        alerts = [
            _rail_alert("Train #5319 is canceled between Lansdale and Suburban Station."),
            _rail_alert("Train #5319 is canceled due to a crew shortage."),
        ][::order]
        assert cancelled_trains(alerts) == {"5319": None}

    def test_unrecognized_wording_is_warned_once(self, monkeypatch, caplog):
        monkeypatch.setattr(client_module, "_WARNED_ALERT_IDS", set())
        reworded = _rail_alert("Train #1234 has been canceled.", alert_id="139500")
        unrelated = _rail_alert("Train #1234 is operating 10 minutes late.", alert_id="139501")

        assert unmatched_cancellations([reworded, unrelated]) == [reworded]
        assert cancelled_trains([reworded, unrelated]) == {}
        cancelled_trains([reworded, unrelated])

        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert [r.getMessage() for r in warnings] == [
            (
                "Rail alert 139500 looks like a train cancellation in wording septa-api "
                "doesn't recognize, so it isn't flagged: Train #1234 has been canceled."
            )
        ]


class TestStopDepartures:
    async def test_overlays_live_delay_by_trip(self, session):
        session.add(
            "BusSchedules/index.php",
            {
                "17": [
                    _scheduled("993240", "11/30/26 07:58 am"),
                    _scheduled("993241", "11/30/26 08:10 am"),
                ],
                "27": [_scheduled("996932", "11/30/26 08:00 am", route="27")],
            },
        )
        session.add("TransitView/index.php", {"bus": [_vehicle(late=4)]})

        departures = await SeptaClient(session).async_get_stop_departures("17842", "17")

        assert [(d.trip_id, d.delay_minutes, d.vehicle_id, d.realtime) for d in departures] == [
            ("993240", 4, "7479", True),
            ("993241", None, None, False),
        ]
        assert departures[0].scheduled == _at(2026, 11, 30, 7, 58)
        assert departures[0].expected == _at(2026, 11, 30, 8, 2)
        assert departures[1].expected == _at(2026, 11, 30, 8, 10)
        assert departures[0].direction_id == 1

    async def test_flags_cancelled_trips(self, session):
        session.add(
            "BusSchedules/index.php",
            {
                "17": [
                    _scheduled("870680", "11/30/26 07:58 am"),
                    _scheduled("993241", "11/30/26 08:10 am"),
                ]
            },
        )
        session.add("TransitView/index.php", [])
        client = SeptaClient(session)

        flagged = await client.async_get_stop_departures(
            "17842", "17", cancelled_trip_ids={"870680", "unrelated"}
        )
        unflagged = await client.async_get_stop_departures("17842", "17")

        assert [(d.trip_id, d.cancelled, d.realtime) for d in flagged] == [
            ("870680", True, False),
            ("993241", False, False),
        ]
        assert not any(d.cancelled for d in unflagged)

    async def test_subway_is_timetable_only(self, session):
        session.add(
            "BusSchedules/index.php", {"L1": [_scheduled("979962", "11/30/26 07:59 am", "L1")]}
        )
        session.add("TransitView/index.php", [])
        (departure,) = await SeptaClient(session).async_get_stop_departures("416", "L1")
        assert not departure.realtime

    async def test_route_not_serving_stop(self, session):
        # SEPTA ignores the route and returns every route at the stop.
        session.add("BusSchedules/index.php", {"17": [_scheduled("993240", "11/30/26 07:58 am")]})
        session.add("TransitView/index.php", [])
        assert await SeptaClient(session).async_get_stop_departures("17842", "L1") == []


class TestVehicles:
    async def test_parses_vehicle(self, session):
        session.add(
            "TransitView/index.php", {"bus": [_vehicle(), _vehicle(late=999, heading=None)]}
        )
        first, unknown = await SeptaClient(session).async_get_vehicles("17")

        assert (first.vehicle_id, first.trip_id, first.direction) == (
            "7479",
            "993240",
            "Northbound",
        )
        assert (first.latitude, first.longitude, first.heading) == (39.926705, -75.178986, 9.3)
        assert first.delay_minutes == 2
        assert first.updated == datetime.fromtimestamp(1796039460, TIMEZONE)
        assert (unknown.delay_minutes, unknown.heading) == (None, None)

    async def test_no_vehicles(self, session):
        session.add("TransitView/index.php", [])
        assert await SeptaClient(session).async_get_vehicles("B1") == []


def _empty_feed() -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    return feed.SerializeToString()


def _alert_feed() -> bytes:
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    route_alert = feed.entity.add(id="134251").alert
    route_alert.informed_entity.add(route_id="L1")
    route_alert.cause = gtfs_realtime_pb2.Alert.CONSTRUCTION
    route_alert.effect = gtfs_realtime_pb2.Alert.MODIFIED_SERVICE
    route_alert.severity_level = gtfs_realtime_pb2.Alert.SEVERE
    route_alert.header_text.translation.add(text="11th St Station Closed", language="en")
    route_alert.description_text.translation.add(text=" Use 13th St. ", language="en")
    route_alert.url.translation.add(text="https://www.septa.org/alerts", language="en")
    route_alert.active_period.add(start=1788580860, end=1819684740)
    trip_alert = feed.entity.add(id="1").alert
    trip_alert.informed_entity.add().trip.trip_id = "870680"
    trip_alert.effect = gtfs_realtime_pb2.Alert.NO_SERVICE
    feed.entity.add(id="gone", is_deleted=True).alert.informed_entity.add(route_id="17")
    return feed.SerializeToString()


class TestAlerts:
    async def test_parses_both_feeds(self, session):
        bus, rail = ALERT_FEED_URLS
        session.add(bus, _alert_feed())
        session.add(rail, _empty_feed())

        route, trip = await SeptaClient(session).async_get_alerts()

        assert [u for u, _ in session.calls] == [bus, rail]
        assert (route.route_ids, route.trip_ids) == (frozenset({"L1"}), frozenset())
        assert (route.cause, route.effect, route.severity) == (
            "CONSTRUCTION",
            "MODIFIED_SERVICE",
            "SEVERE",
        )
        assert (route.header, route.description, route.url) == (
            "11th St Station Closed",
            "Use 13th St.",
            "https://www.septa.org/alerts",
        )
        assert route.is_active(datetime.fromtimestamp(1788580860, TIMEZONE))
        assert not route.is_active(datetime.fromtimestamp(1819684740, TIMEZONE))
        assert (trip.route_ids, trip.trip_ids, trip.effect) == (
            frozenset(),
            frozenset({"870680"}),
            "NO_SERVICE",
        )
        assert trip.url is None
        assert trip.is_active(_at(2026, 11, 30))

    async def test_invalid_feed(self, session):
        for url in ALERT_FEED_URLS:
            session.add(url, b"<html>not protobuf</html>")
        with pytest.raises(SeptaError):
            await SeptaClient(session).async_get_alerts()


class TestErrors:
    async def test_bad_request_message(self, session):
        session.add(
            "Arrivals/index.php",
            {"error": "Ensure 'req1' is assigned a valid Regional Rail station name."},
            status=400,
        )
        with pytest.raises(SeptaRequestError, match="valid Regional Rail station"):
            await SeptaClient(session).async_get_station_departures("Nowhere")

    async def test_server_error(self, session):
        session.add("TransitView/index.php", b"oops", status=503)
        with pytest.raises(SeptaConnectionError, match="503"):
            await SeptaClient(session).async_get_vehicles("17")

    @pytest.mark.parametrize("error", [aiohttp.ClientConnectionError("boom"), TimeoutError()])
    async def test_network_error(self, session, error):
        session.routes["TransitView/index.php"] = error
        with pytest.raises(SeptaConnectionError):
            await SeptaClient(session).async_get_vehicles("17")

    async def test_invalid_json(self, session):
        session.add("TransitView/index.php", b"<html>")
        with pytest.raises(SeptaError):
            await SeptaClient(session).async_get_vehicles("17")


def _detour_info(direction: str, reason: str, start: str, end: str, **extra: str) -> dict:
    return {
        "route_direction": direction,
        "reason": reason,
        "start_location": extra.get("start_location", "11th St  & Snyder Ave "),
        "end_location": extra.get("end_location", "11th St & Moore "),
        "start_date_time": start,
        "end_date_time": end,
        "current_message": extra.get(
            "message", " 24/7 until 4pm 12/1/26 NB via 11th St  L  - Snyder Ave "
        ),
    }


def _detour_alert(alert_id: str, route: str, header: str, start: datetime) -> Alert:
    return Alert(
        id=alert_id,
        route_ids=frozenset({route}),
        trip_ids=frozenset(),
        cause="OTHER_CAUSE",
        effect="DETOUR",
        severity="WARNING",
        header=header,
        description="",
        url=None,
        active_periods=((start, None),),
    )


class TestDetours:
    async def test_parses_route_45(self, session):
        # Trimmed from the live feed, 2026-11-30.
        session.add(
            "BusDetours/index.php",
            [
                {
                    "route_id": "45",
                    "route_info": [
                        _detour_info(
                            "NB",
                            "Streets Department ",
                            "11/30/2026  12:19 PM",
                            "12/1/2026   4:00 PM",
                        )
                    ],
                },
                {"route_id": "6", "route_info": [_detour_info("LOOP", "Hazard", "", "")]},
            ],
        )
        detour, loop = await SeptaClient(session).async_get_detours()

        assert (detour.route_id, detour.direction, detour.reason) == (
            "45",
            "Northbound",
            "Streets Department",
        )
        assert (detour.start_location, detour.end_location) == (
            "11th St & Snyder Ave",
            "11th St & Moore",
        )
        assert (detour.start, detour.end) == (_at(2026, 11, 30, 12, 19), _at(2026, 12, 1, 16, 0))
        assert detour.message == "24/7 until 4pm 12/1/26 NB via 11th St L - Snyder Ave"
        assert (loop.direction, loop.start, loop.end) == ("Loop", None, None)

    async def test_no_detours(self, session):
        session.add("BusDetours/index.php", [])
        assert await SeptaClient(session).async_get_detours() == []

    async def test_match_by_route_reason_and_start(self, session):
        session.add(
            "BusDetours/index.php",
            [
                {
                    "route_id": "45",
                    "route_info": [
                        _detour_info("NB", "Streets Department ", "11/30/2026 12:19 PM", "")
                    ],
                },
                {
                    # Both directions detoured with the same reason and time.
                    "route_id": "76",
                    "route_info": [
                        _detour_info("NB", "Construction", "11/30/2026 7:00 AM", ""),
                        _detour_info("SB", "Construction", "11/30/2026 7:00 AM", ""),
                    ],
                },
            ],
        )
        detours = await SeptaClient(session).async_get_detours()
        alerts = [
            _detour_alert("a45", "45", "Streets Department", _at(2026, 11, 30, 12, 19)),
            _detour_alert("a76", "76", "Construction", _at(2026, 11, 30, 7, 0)),
            # Same route and reason, different start: a different detour.
            _detour_alert("other", "45", "Streets Department", _at(2026, 11, 29, 9, 0)),
        ]

        matches = match_detours(alerts, detours)

        assert {k: [d.direction for d in v] for k, v in matches.items()} == {
            "a45": ["Northbound"],
            "a76": ["Northbound", "Southbound"],
        }

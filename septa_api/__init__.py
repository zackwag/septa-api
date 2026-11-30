"""Python API client for SEPTA (Southeastern Pennsylvania Transportation Authority)."""

from .catalog import Catalog, Route, RouteDirection, load_catalog
from .client import (
    TIMEZONE,
    SeptaClient,
    cancelled_trains,
    match_detours,
    unmatched_cancellations,
)
from .exceptions import SeptaConnectionError, SeptaError, SeptaRequestError
from .models import Alert, Detour, StopDeparture, TrainDeparture, Trip, TripLeg, Vehicle

__all__ = [
    "TIMEZONE",
    "Alert",
    "Catalog",
    "Detour",
    "Route",
    "RouteDirection",
    "SeptaClient",
    "SeptaConnectionError",
    "SeptaError",
    "SeptaRequestError",
    "StopDeparture",
    "TrainDeparture",
    "Trip",
    "TripLeg",
    "Vehicle",
    "cancelled_trains",
    "load_catalog",
    "match_detours",
    "unmatched_cancellations",
]

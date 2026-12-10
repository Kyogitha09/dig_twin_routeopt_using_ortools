"""Distance estimates used for routing optimization."""

from __future__ import annotations

from math import asin, cos, radians, sin, sqrt
from typing import Protocol


class DistanceProvider(Protocol):
    def distance_km(self, origin: dict, destination: dict) -> float:
        """Return the planning distance between two coordinate records."""


class ApproximateRoadDistance:
    """Estimate road distance as great-circle distance multiplied by a detour factor."""

    def __init__(self, detour_factor: float = 1.25) -> None:
        if detour_factor < 1:
            raise ValueError("detour_factor must be at least 1")
        self.detour_factor = detour_factor

    def distance_km(self, origin: dict, destination: dict) -> float:
        lat1 = radians(origin["latitude"])
        lat2 = radians(destination["latitude"])
        delta_lat = lat2 - lat1
        delta_lon = radians(destination["longitude"] - origin["longitude"])
        haversine = (
            sin(delta_lat / 2) ** 2
            + cos(lat1) * cos(lat2) * sin(delta_lon / 2) ** 2
        )
        great_circle_km = 6371.0088 * 2 * asin(sqrt(haversine))
        return great_circle_km * self.detour_factor


# OSRM road geometry is only for drawing and truck movement; solver distances and costs come from this module.

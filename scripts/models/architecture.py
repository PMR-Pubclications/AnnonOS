import math
from dataclasses import dataclass, field
from typing import Dict, List


EARTH_RADIUS_M = 6371008.8  # Mean WGS84 volumetric/aut Halic reference radius in meters


@dataclass(frozen=True)
class Waypoint:
    lat_deg: float
    lon_deg: float
    alt_m: float = 0.0
    label: str = ""


@dataclass(frozen=True)
class CourseLeg:
    index: int
    from_label: str
    to_label: str
    distance_m: float
    initial_bearing_deg: float
    delta_alt_m: float
    polled_sources: List[str] = field(default_factory=list)
    guardrail_disclosures: Dict[str, object] = field(default_factory=dict)


def haversine_distance_m(a: Waypoint, b: Waypoint) -> float:
    """Direct spherical surface distance in meters between two WGS84 waypoints."""
    lat1, lon1 = math.radians(a.lat_deg), math.radians(a.lon_deg)
    lat2, lon2 = math.radians(b.lat_deg), math.radians(b.lon_deg)

    dlat = lat2 - lat1
    dlon = lon2 - lon1

    sin_half_lat = math.sin(dlat / 2.0)
    sin_half_lon = math.sin(dlon / 2.0)

    h = (
        sin_half_lat * sin_half_lat
        + math.cos(lat1) * math.cos(lat2) * sin_half_lon * sin_half_lon
    )
    # Clamp strictly to [0.0, 1.0] only for floating-point domain safety in asin
    h_clamped = 0.0 if h < 0.0 else (1.0 if h > 1.0 else h)
    return 2.0 * EARTH_RADIUS_M * math.asin(math.sqrt(h_clamped))


def initial_bearing_deg(a: Waypoint, b: Waypoint) -> float:
    """Direct forward azimuth in degrees [0, 360) from waypoint a to waypoint b."""
    lat1, lon1 = math.radians(a.lat_deg), math.radians(a.lon_deg)
    lat2, lon2 = math.radians(b.lat_deg), math.radians(b.lon_deg)
    dlon = lon2 - lon1

    x = math.sin(dlon) * math.cos(lat2)
    y = (
        math.cos(lat1) * math.sin(lat2)
        - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    )
    bearing = math.degrees(math.atan2(x, y))
    return (bearing + 360.0) % 360.0


def chart_course(
    waypoints: List[Waypoint],
    polled_sources: List[str],
    guardrail_config: Dict[str, object],
) -> List[CourseLeg]:
    """Build ordered course legs with explicit guardrail disclosure on every leg."""
    if len(waypoints) < 2:
        raise ValueError("At least two waypoints are required to chart a course.")

    legs: List[CourseLeg] = []
    for i in range(len(waypoints) - 1):
        start = waypoints[i]
        end = waypoints[i + 1]
        legs.append(
            CourseLeg(
                index=i,
                from_label=start.label or f"WP-{i}",
                to_label=end.label or f"WP-{i + 1}",
                distance_m=haversine_distance_m(start, end),
                initial_bearing_deg=initial_bearing_deg(start, end),
                delta_alt_m=end.alt_m - start.alt_m,
                polled_sources=list(polled_sources),
                guardrail_disclosures=dict(guardrail_config),
            )
        )
    return legs

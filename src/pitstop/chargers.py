"""EV charging-station discovery via OpenStreetMap's Overpass API.

Covers **locations + capability** — operator, plug types, max kW, fee, access —
which is what most "where can I charge near X" questions need. Only OSM's `fee`
yes/no flag is parsed, no price field: some nodes do carry a `charge` tag, but
it is unvalidated free text, so pitstop never reports a per-kWh price."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from . import core, cpo_tariffs, overpass
from .core import haversine_km, now_iso
from .validation import validate_search, validate_nonnegative, validate_download
from .results import SearchResults, coverage_of

# Map OSM `socket:<key>` to a human-readable plug name.
_SOCKET_TYPES = {
    "type2": "Type 2 (AC)",
    "type2_combo": "CCS Type 2",
    "type2_cable": "Type 2 (AC, tethered)",
    "type1": "Type 1 (AC)",
    "type1_combo": "CCS Type 1",
    "chademo": "CHAdeMO",
    "schuko": "Schuko (domestic)",
    "tesla_supercharger": "Tesla Supercharger",
    "tesla_destination": "Tesla Destination",
    "tesla_supercharger_ccs": "Tesla Supercharger (CCS)",
    "tesla_standard": "Tesla",
}


@dataclass
class Socket:
    type: str  # human-readable
    count: int = 1
    max_power_kw: float | None = None
    osm_key: str = ""

    def to_dict(self) -> dict:
        d = {"type": self.type, "count": self.count}
        if self.max_power_kw is not None:
            d["max_power_kw"] = self.max_power_kw
        return d


@dataclass
class EvStation:
    osm_id: int
    name: str
    operator: str
    lat: float
    lon: float
    capacity: int | None
    sockets: list[Socket] = field(default_factory=list)
    max_power_kw: float | None = None
    fee: bool | None = None
    access: str = ""
    opening_hours: str = ""
    distance_km: float | None = None
    tariff_info_url: str | None = None  # operator's official tariff page

    def to_dict(self) -> dict:
        d = {
            "osm_id": self.osm_id,
            "name": self.name,
            "operator": self.operator,
            "lat": self.lat,
            "lon": self.lon,
            "navigation_url": core.navigation_url(self.lat, self.lon),
            "sockets": [s.to_dict() for s in self.sockets],
        }
        if self.capacity is not None:
            d["capacity"] = self.capacity
        if self.max_power_kw is not None:
            d["max_power_kw"] = self.max_power_kw
        if self.fee is not None:
            d["fee"] = self.fee
        if self.access:
            d["access"] = self.access
        if self.opening_hours:
            d["opening_hours"] = self.opening_hours
        if self.distance_km is not None:
            d["distance_km"] = self.distance_km
        if self.tariff_info_url:
            d["tariff_info_url"] = self.tariff_info_url
        return d

    def to_geojson_feature(self) -> dict:
        props = self.to_dict()
        lat = props.pop("lat")
        lon = props.pop("lon")
        return {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": props,
        }


def _parse_kw(raw: str | None) -> float | None:
    """Pull a kW number out of OSM strings like '22 kW', '50kW', '22000 W', '22'."""
    if not raw:
        return None
    s = str(raw).strip().lower().replace(",", ".")
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(kw|w)?", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or "kw").lower()
    if unit == "w":
        val /= 1000.0
    return round(val, 1)


def _parse_yes_no(raw: str | None) -> bool | None:
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if s in ("yes", "true", "1"):
        return True
    if s in ("no", "false", "0"):
        return False
    return None


def parse_element(el: dict) -> EvStation | None:
    """Parse one OSM node/way element with `tags` into an EvStation."""
    tags = el.get("tags") or {}
    if tags.get("amenity") != "charging_station":
        return None
    lat = el.get("lat")
    lon = el.get("lon")
    # ways have center.lat/lon via Overpass `out center`
    if lat is None or lon is None:
        center = el.get("center") or {}
        lat, lon = center.get("lat"), center.get("lon")
    if lat is None or lon is None:
        return None

    try:
        lat, lon = float(lat), float(lon)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(lat) or not -90 <= lat <= 90 or not math.isfinite(lon) or not -180 <= lon <= 180:
        return None

    sockets: list[Socket] = []
    seen_subkeys: list[str] = []
    for k in tags:
        if not k.startswith("socket:"):
            continue
        parts = k.split(":")
        if len(parts) == 2 or (len(parts) == 3 and parts[2] in ("output", "max_power")):
            subkey = parts[1]
            if subkey and subkey not in seen_subkeys:
                seen_subkeys.append(subkey)

    for subkey in seen_subkeys:
        base_key = f"socket:{subkey}"
        raw_count = tags.get(base_key)
        if raw_count is not None:
            raw_s = str(raw_count).strip().lower()
            if raw_s in ("no", "false"):
                continue
            try:
                count = int(raw_s)
            except (TypeError, ValueError):
                count = 1
            if count <= 0:
                continue
        else:
            count = 1
        power = _parse_kw(tags.get(f"{base_key}:output") or tags.get(f"{base_key}:max_power"))
        sockets.append(Socket(
            type=_SOCKET_TYPES.get(subkey, subkey.replace("_", " ").title()),
            count=count,
            max_power_kw=power,
            osm_key=subkey,
        ))

    max_kw = max((s.max_power_kw for s in sockets if s.max_power_kw is not None), default=None)
    try:
        capacity = int(tags["capacity"]) if "capacity" in tags else None
    except (TypeError, ValueError):
        capacity = None

    return EvStation(
        osm_id=el.get("id", 0),
        name=tags.get("name", "").strip(),
        operator=tags.get("operator", "").strip(),
        lat=float(lat),
        lon=float(lon),
        capacity=capacity,
        sockets=sockets,
        max_power_kw=max_kw,
        fee=_parse_yes_no(tags.get("fee")),
        access=tags.get("access", "").strip(),
        opening_hours=tags.get("opening_hours", "").strip(),
    )


def _overpass_query(lat: float, lon: float, radius_m: int) -> str:
    return (
        "[out:json][timeout:25];\n"
        f"( node[\"amenity\"=\"charging_station\"](around:{radius_m},{lat},{lon});\n"
        f"  way[\"amenity\"=\"charging_station\"](around:{radius_m},{lat},{lon}); );\n"
        "out body center;"
    )


def find_chargers(
    *,
    near: tuple[float, float],
    radius_km: float = 10.0,
    operator: str = "",
    socket: str = "",
    min_power_kw: float = 0.0,
    free_only: bool = False,
    public_only: bool = False,
    refresh: bool = False,
    timeout: int = overpass.DEFAULT_TIMEOUT,
    max_age: int = overpass.DEFAULT_MAX_AGE,
    limit: int = 0,
) -> tuple[list[EvStation], str | None]:
    """Fetch and filter EV charging stations from OSM around a point.
    Returns (stations, error_msg)."""
    validate_search(near, radius_km, limit)
    validate_nonnegative(min_power_kw=min_power_kw)
    validate_download(timeout, max_age)
    # No Italy bbox check: that bound is for the fuel data, OSM EV lookups are not.
    radius_m = max(1, math.ceil(radius_km * 1000))
    freshness: dict = {}
    elements, error = overpass.fetch_elements(_overpass_query(near[0], near[1], radius_m),
                                               refresh=refresh, timeout=timeout,
                                               max_age=max_age, metadata=freshness)

    out: list[EvStation] = []
    op_lc = operator.strip().lower()
    sock_lc = socket.strip().lower()
    for el in elements:
        st = parse_element(el)
        if st is None:
            continue
        if op_lc and op_lc not in st.operator.lower():
            continue
        matching_sockets = (
            [s for s in st.sockets if sock_lc in (s.type.lower() + " " + s.osm_key.lower())]
            if sock_lc else st.sockets
        )
        if sock_lc and not matching_sockets:
            continue
        if min_power_kw > 0:
            if sock_lc:
                if not any(s.max_power_kw is not None and s.max_power_kw >= min_power_kw
                           for s in matching_sockets):
                    continue
            elif st.max_power_kw is None or st.max_power_kw < min_power_kw:
                continue
        # Unknown fee/access must not pass affirmative filters: --free means
        # fee=no, not "fee is not yes"; --public means an explicit public tag.
        if free_only and st.fee is not False:
            continue
        if public_only and st.access.lower() not in ("public", "yes", "permissive"):
            continue
        distance = haversine_km(near[0], near[1], st.lat, st.lon)
        if distance > radius_km:
            continue
        st.distance_km = round(distance, 2)
        st.tariff_info_url = cpo_tariffs.lookup(st.operator)
        out.append(st)

    out.sort(key=lambda s: s.distance_km if s.distance_km is not None else math.inf)
    return SearchResults(out, fetched_count=len(elements), limit=limit, freshness=freshness), error


def response_envelope(stations: list[EvStation], query: dict, error: str | None = None,
                      location: dict | None = None) -> dict:
    env = {
        "source": overpass.SOURCE_NAME,
        "source_url": overpass.SOURCE_URL,
        "generated_at": core.now_iso(),
        "query": query,
        "count": len(stations),
        "coverage": coverage_of(stations),
        "freshness": getattr(stations, "freshness", {}),
        "stations": [s.to_dict() for s in stations],
        "disclaimer": (
            "Unofficial tool. EV-charger data from OpenStreetMap via Overpass API "
            "(© OpenStreetMap contributors, ODbL). Coverage and freshness vary. "
            "Power, plug types, and access fields reflect what mappers entered — "
            "verify on-site or via the operator before relying on them. "
            "Per-station tariffs are NOT returned here: pitstop parses OpenStreetMap's "
            "`fee` yes/no flag and no price field, so any per-kWh figure a mapper typed "
            "into OSM is neither read nor validated. The `tariff_info_url` field on each "
            "station, when present, links to the operator's own official tariff page."
        ),
    }
    if error:
        env["error"] = error
    if location is not None:
        env["location"] = location
    return env


def geojson_envelope(stations: list[EvStation], query: dict, error: str | None = None,
                     location: dict | None = None) -> dict:
    env = {
        "type": "FeatureCollection",
        "metadata": {
            "source": overpass.SOURCE_NAME,
            "generated_at": core.now_iso(),
            "query": query,
            "coverage": coverage_of(stations),
            "freshness": getattr(stations, "freshness", {}),
            "disclaimer": (
                "Unofficial tool. EV-charger data from OpenStreetMap via Overpass API "
                "(© OpenStreetMap contributors, ODbL). Coverage and freshness vary. "
                "Power, plug types, and access fields reflect what mappers entered — "
                "verify on-site or via the operator before relying on them."
            ),
        },
        "features": [s.to_geojson_feature() for s in stations],
    }
    if error:
        env["metadata"]["error"] = error
    if location is not None:
        env["metadata"]["location"] = location
    return env

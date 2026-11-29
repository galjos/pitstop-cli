"""MCP server exposing pitstop's Italian fuel-price data as agent tools.

Thin wrapper over pitstop.core (the same logic the CLI uses). Requires the
optional `mcp` extra: pip install "pitstop-cli[mcp]". Run with `pitstop-mcp`."""

from typing import Any, Optional

try:  # mcp 2.x renamed FastMCP to MCPServer and moved ToolAnnotations out of mcp.types
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp_types import ToolAnnotations
    _ANNOTATIONS_KW = {"read_only_hint": True, "destructive_hint": False,
                       "idempotent_hint": True, "open_world_hint": True}
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.types import ToolAnnotations
    _ANNOTATIONS_KW = {"readOnlyHint": True, "destructiveHint": False,
                       "idempotentHint": True, "openWorldHint": True}

from . import chargers as ev_chargers
from . import core, geocoding, validation

mcp = _Server("pitstop")
_READ_ONLY = ToolAnnotations(**_ANNOTATIONS_KW)

_CAVEATS = (
    " Daily data (~08:00 the day before price_extraction_date), Italy only. "
    "`fuel` accepts comma-separated names (substring unless exact_fuel=True). "
    "`comune` accepts EN/DE/FR city names. "
    "`median_basis` is `screened` (carries regional_median, deviation_pct, and optional "
    "`outlier: true` when >15% below median or below Tukey lower fence Q1-1.5*IQR) or "
    "`unscreened` (too few samples, so no outlier check ran). "
    "Check `quality`, `coverage`, and `freshness`."
)

_FIND_STATIONS_DESC = (
    "Find Italian fuel stations and prices from MIMIT open data. Filter by comune, "
    "provincia, brand, fuel, near (\"lat,lon\") + radius_km, self_only/served_only, "
    "min_price, max_age_days, max_deviation_pct, drop_outliers. Set cheapest=True to "
    "sort by price (ties broken by distance)." + _CAVEATS
)

_FIND_CHEAPEST_DESC = (
    "Find cheapest Italian stations for a fuel by comune, provincia, brand, or near "
    "(\"lat,lon\") + radius_km (ties broken by distance). Defaults apply a fuel-aware "
    "min_price floor, 90-day freshness filter, and drop_outliers=True." + _CAVEATS
)


def _parse_near(near: str) -> Optional[tuple]:
    if not near.strip():
        return None
    return validation.parse_near(near)


@mcp.tool(annotations=_READ_ONLY, structured_output=True)
def list_fuels() -> dict[str, Any]:
    """List the fuel-type names in the Italian MIMIT fuel dataset, with the number
    of price rows for each. Call this first to discover exact `fuel` values."""
    ds = core.load()
    counts: dict[str, int] = {}
    for st in ds.stations.values():
        for p in st.prices:
            counts[p.fuel] = counts.get(p.fuel, 0) + 1
    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return {
        "source": core.SOURCE_NAME,
        "price_extraction_date": ds.price_date,
        "fuels": [{"fuel": f, "count": c} for f, c in items],
    }


@mcp.tool(annotations=_READ_ONLY, structured_output=True)
def get_stats(fuel: str = "", exact_fuel: bool = False, provincia: str = "") -> dict[str, Any]:
    """Get macro price statistics (median, min, max) per Italian province and
    nationally. `fuel` and `provincia` accept comma-separated values (e.g.
    provincia='TN,BZ'); set exact_fuel=True to exclude blends."""
    ds = core.load()
    stats = core.fuel_stats(ds, fuel=fuel, exact_fuel=exact_fuel, provincia=provincia)
    return {
        "source": core.SOURCE_NAME,
        "price_extraction_date": ds.price_date,
        "generated_at": core.now_iso(),
        "freshness": ds.freshness,
        "stats": stats,
    }


@mcp.tool(description=_FIND_STATIONS_DESC, annotations=_READ_ONLY, structured_output=True)
def find_stations(
    fuel: str = "",
    exact_fuel: bool = False,
    comune: str = "",
    provincia: str = "",
    brand: str = "",
    near: str = "",
    radius_km: float = 10.0,
    self_only: bool = False,
    served_only: bool = False,
    cheapest: bool = False,
    min_price: float = 0.0,
    max_age_days: int = 0,
    max_deviation_pct: float = 0.0,
    drop_outliers: bool = False,
    limit: int = 20,
) -> dict[str, Any]:
    near_coords = _parse_near(near)
    validation.validate_search(near_coords, radius_km, limit)
    validation.validate_nonnegative(min_price=min_price, max_age_days=max_age_days,
                                    max_deviation_pct=max_deviation_pct)
    ds = core.load()
    comune_norm = geocoding.normalize_comune(comune)
    stations = core.query_stations(
        ds,
        comune=comune_norm,
        provincia=provincia,
        brand=brand,
        near=near_coords,
        radius_km=radius_km,
        fuel=fuel,
        exact_fuel=exact_fuel,
        self_only=self_only,
        served_only=served_only,
        cheapest=cheapest,
        min_price=min_price,
        max_age_days=max_age_days,
        max_deviation_pct=max_deviation_pct,
        drop_outliers=drop_outliers,
        limit=limit,
    )
    query = {
        k: v
        for k, v in {
            "fuel": fuel,
            "exact_fuel": exact_fuel or None,
            "comune": comune_norm or None,
            "provincia": provincia,
            "brand": brand,
            "near": near,
            "radius_km": radius_km if near.strip() else None,
            "self": self_only or None,
            "served": served_only or None,
            "cheapest": cheapest or None,
            "min_price": min_price or None,
            "fresh_within_days": max_age_days or None,
            "max_deviation_pct": max_deviation_pct or None,
            "drop_outliers": drop_outliers or None,
            "limit": limit,
        }.items()
        if v not in ("", None, False)
    }
    return core.response_envelope(ds, stations, query)


@mcp.tool(description=_FIND_CHEAPEST_DESC, annotations=_READ_ONLY, structured_output=True)
def find_cheapest(
    fuel: str,
    comune: str = "",
    provincia: str = "",
    brand: str = "",
    near: str = "",
    radius_km: float = 10.0,
    self_only: bool = False,
    served_only: bool = False,
    exact_fuel: bool = False,
    min_price: float = -1.0,
    max_age_days: int = -1,
    max_deviation_pct: float = 0.0,
    drop_outliers: bool = True,
    limit: int = 5,
) -> dict[str, Any]:
    near_coords = _parse_near(near)
    validation.validate_search(near_coords, radius_km, limit)
    if min_price == -1:
        min_price = core.default_floor(fuel)
    if max_age_days == -1:
        max_age_days = 90  # ignore stale records when ranking by price
    validation.validate_nonnegative(min_price=min_price, max_age_days=max_age_days,
                                    max_deviation_pct=max_deviation_pct)
    ds = core.load()
    comune_norm = geocoding.normalize_comune(comune)
    stations = core.query_stations(
        ds,
        comune=comune_norm,
        provincia=provincia,
        brand=brand,
        near=near_coords,
        radius_km=radius_km,
        fuel=fuel,
        exact_fuel=exact_fuel,
        self_only=self_only,
        served_only=served_only,
        cheapest=True,
        min_price=min_price,
        max_age_days=max_age_days,
        max_deviation_pct=max_deviation_pct,
        drop_outliers=drop_outliers,
        limit=limit,
    )
    query: dict = {
        "fuel": fuel,
        "cheapest": True,
        "min_price": min_price,
        "fresh_within_days": max_age_days,
        "drop_outliers": drop_outliers,
    }
    if exact_fuel:
        query["exact_fuel"] = True
    if comune_norm:
        query["comune"] = comune_norm
    if provincia:
        query["provincia"] = provincia
    if brand:
        query["brand"] = brand
    if near.strip():
        query["near"] = near
        query["radius_km"] = radius_km
    if self_only:
        query["self"] = True
    if served_only:
        query["served"] = True
    return core.response_envelope(ds, stations, query)


_FIND_CHARGERS_DESC = (
    "Find EV charging stations from OpenStreetMap near `near` (\"lat,lon\"), `comune`, "
    "or 6-digit ISTAT `comune_id` (discover with find_places; pass `provincia` for "
    "duplicate names). Filters: operator, socket, min_power_kw (applied to the matching "
    "socket when socket is set), free_only, public_only. Parses OSM's `fee` yes/no flag "
    "and never returns €/kWh prices; surface `tariff_info_url`, location warnings, "
    "errors, coverage, and freshness."
)


@mcp.tool(description=_FIND_CHARGERS_DESC, annotations=_READ_ONLY, structured_output=True)
def find_chargers(
    near: str = "",
    comune: str = "",
    radius_km: float = 10.0,
    operator: str = "",
    socket: str = "",
    min_power_kw: float = 0.0,
    free_only: bool = False,
    public_only: bool = False,
    limit: int = 20,
    provincia: str = "",
    comune_id: str = "",
) -> dict[str, Any]:
    near_coords = _parse_near(near)
    validation.validate_search(near_coords, radius_km, limit)
    validation.validate_nonnegative(min_power_kw=min_power_kw)
    (lat, lon), location = geocoding.resolve_search_location(near, comune, provincia, comune_id)

    stations, error = ev_chargers.find_chargers(
        near=(lat, lon), radius_km=radius_km, operator=operator, socket=socket,
        min_power_kw=min_power_kw, free_only=free_only, public_only=public_only, limit=limit,
    )
    query = {"near": f"{lat},{lon}", "radius_km": radius_km}
    if comune:
        query["comune"] = comune
    if provincia:
        query["provincia"] = provincia
    if comune_id:
        query["comune_id"] = comune_id
    if operator:
        query["operator"] = operator
    if socket:
        query["socket"] = socket
    if min_power_kw > 0:
        query["min_power_kw"] = min_power_kw
    if free_only:
        query["free"] = True
    if public_only:
        query["public"] = True
    return ev_chargers.response_envelope(stations, query, error=error, location=location)


@mcp.tool(annotations=_READ_ONLY, structured_output=True)
def find_places(query: str, provincia: str = "", limit: int = 20) -> dict[str, Any]:
    """Find Italian municipality names, province codes, and six-digit ISTAT IDs.
    Use before a charger search when a municipality name is ambiguous; pass the
    chosen comune_id or provincia to find_chargers. Supports names such as Bozen.
    """
    validation.validate_search(None, 1, limit)
    places = geocoding.find_municipalities(query, provincia)
    matched = len(places)
    if limit:
        places = places[:limit]
    return {"source": geocoding.COMUNI_SOURCE_NAME, "source_url": geocoding.COMUNI_URL,
            "query": query, "count": len(places), "matched_count": matched,
            "truncated": len(places) < matched, "places": [p.to_dict() for p in places]}


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()

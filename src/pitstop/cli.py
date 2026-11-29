"""pitstop command-line surface: JSON-first, stdlib-only.

Exit codes: 0 success, 1 runtime error, 2 usage error."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error

from . import core, validation
from .version import __version__

# Must state both halves of the rule core.query_stations applies, or a Tukey-only
# flagged row prints a legend that is false for that row.
_OUTLIER_LEGEND = (
    "? price >15% below its (fuel, provincia) median, or below that bucket's "
    "Tukey lower fence (Q1-1.5*IQR) — may be a misreport."
)

# Without this mark an unscreened price prints exactly like a screened-and-clean one.
_UNSCREENED_LEGEND = (
    "~ price is unscreened: its (fuel, provincia) bucket held too few samples "
    "for a median, so no outlier check ran on it — it is shown as reported."
)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return 2
    try:
        return args.func(args)
    except validation.QueryError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except urllib.error.URLError as e:
        print(f"error: could not fetch source data: {e}", file=sys.stderr)
        return 1
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pitstop",
        description=(
            "Italian fuel prices and EV charger discovery from MIMIT and "
            "OpenStreetMap. Unofficial; JSON and readable tables."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  pitstop stations --comune ROMA --fuel Gasolio --cheapest --limit 5\n"
            "  pitstop stations --near 46.498,11.354 --radius 5 --fuel Benzina --self --json\n"
            "  pitstop fuels"
        ),
    )
    p.add_argument("--version", action="version", version=f"pitstop {__version__}")
    p.set_defaults(func=None)
    sub = p.add_subparsers(dest="command")

    stations = sub.add_parser("stations", help="list and filter fuel stations with prices")
    _add_load_args(stations, geojson=True)
    stations.add_argument("--comune", default="", help="municipality name (case-insensitive)")
    stations.add_argument("--provincia", default="", help="2-letter province code, e.g. BZ, RM")
    stations.add_argument("--brand", default="", help="brand/bandiera substring (case-insensitive)")
    stations.add_argument("--near", default="", help='proximity to "lat,lon"')
    stations.add_argument("--radius", "--radius-km", dest="radius", type=float, default=10.0,
                          help="radius in km for --near")
    stations.add_argument("--fuel", default="", help="keep only this fuel (comma-separated, substring unless --exact-fuel)")
    stations.add_argument("--exact-fuel", dest="exact_fuel", action="store_true",
                          help="match --fuel names exactly (case-insensitive) instead of substring")
    stations.add_argument("--self", dest="self_only", action="store_true", help="only self-service prices")
    stations.add_argument("--served", dest="served_only", action="store_true", help="only served prices")
    stations.add_argument("--cheapest", action="store_true", help="sort by ascending price (needs --fuel)")
    stations.add_argument("--min-price", dest="min_price", type=float, default=0.0,
                          help="drop prices below this floor (e.g. 1.2 to skip placeholder values); 0 = off")
    stations.add_argument("--fresh-within-days", "--max-age-days", dest="fresh_days", type=int, default=0,
                          help="keep prices with a known update date within the last N days; 0 = off")
    stations.add_argument("--max-deviation-pct", dest="max_dev_pct", type=float, default=0.0,
                          help="drop prices more than N%% below their (fuel, provincia) median; 0 = off")
    stations.add_argument("--drop-outliers", dest="drop_outliers", action="store_true",
                          help="drop any price flagged outlier (combined 15%% + Tukey IQR rule)")
    stations.add_argument("--no-comune-validate", dest="validate_comune", action="store_false",
                          help="skip validating coordinates against the comune-coords reference")
    stations.add_argument("--limit", type=int, default=20, help="max stations; 0 = no limit")
    stations.set_defaults(func=_cmd_stations)

    fuels = sub.add_parser("fuels", help="list the fuel types present in the dataset")
    _add_load_args(fuels)
    fuels.set_defaults(func=_cmd_fuels)

    stats = sub.add_parser("stats", help="show macro price statistics by province")
    _add_load_args(stats)
    stats.add_argument("--fuel", default="", help="filter stats to these fuels (comma-separated, substring unless --exact-fuel)")
    stats.add_argument("--exact-fuel", dest="exact_fuel", action="store_true",
                       help="match --fuel names exactly (case-insensitive) instead of substring")
    stats.add_argument("--provincia", default="", help="limit provincial rows to 2-letter codes (comma-separated, e.g. TN,BZ); national baseline stays Italy-wide")
    stats.set_defaults(func=_cmd_stats)

    chargers = sub.add_parser("chargers", help="find EV charging stations (OSM)")
    chargers.add_argument("--near", default="", help='proximity to "lat,lon" (or use --comune)')
    chargers.add_argument("--comune", default="", help="center the search on this Italian comune")
    chargers.add_argument("--provincia", default="", help="province code to disambiguate a comune, e.g. TN")
    chargers.add_argument("--comune-id", default="", help="six-digit ISTAT municipality code; discover with places")
    chargers.add_argument("--radius", "--radius-km", dest="radius", type=float, default=10.0,
                          help="radius in km (default 10)")
    chargers.add_argument("--operator", default="", help="operator substring (case-insensitive)")
    chargers.add_argument("--socket", default="", help="plug-type substring, e.g. ccs, chademo, type2")
    chargers.add_argument("--min-power", "--min-power-kw", dest="min_power_kw", type=float, default=0.0,
                          help="minimum power in kW (applied to matching socket when --socket is set)")
    chargers.add_argument("--fast", action="store_true", help="shortcut for --min-power 50")
    chargers.add_argument("--ultra-fast", dest="ultra_fast", action="store_true",
                          help="shortcut for --min-power 150")
    chargers.add_argument("--free", "--free-only", dest="free", action="store_true",
                          help="only chargers explicitly free (fee=no); unknown fee is excluded")
    chargers.add_argument("--public", "--public-only", dest="public", action="store_true",
                          help="only chargers with explicit public/yes/permissive access; unknown access is excluded")
    chargers.add_argument("--limit", type=int, default=20, help="max stations; 0 = no limit")
    charger_format = chargers.add_mutually_exclusive_group()
    charger_format.add_argument("--json", dest="as_json", action="store_true")
    charger_format.add_argument("--geojson", dest="as_geojson", action="store_true", help="emit GeoJSON FeatureCollection")
    chargers.add_argument("--refresh", action="store_true",
                          help="bypass the 7-day OSM cache")
    chargers.add_argument("--timeout", type=int, default=60, help="per-request download timeout in seconds")
    chargers.add_argument("--max-age", type=int, default=7 * 86400, help="maximum OSM cache age in seconds; 0 = unlimited")
    chargers.set_defaults(func=_cmd_chargers)

    places = sub.add_parser("places", help="find municipality names, provinces, and ISTAT IDs")
    places.add_argument("query", nargs="?", default="", help="name, international alias, or ISTAT ID")
    places.add_argument("--provincia", default="", help="province code, e.g. TN")
    places.add_argument("--limit", type=int, default=20, help="max results; 0 = no limit")
    places.add_argument("--json", dest="as_json", action="store_true")
    places.add_argument("--refresh", action="store_true")
    places.add_argument("--timeout", type=int, default=60)
    places.set_defaults(func=_cmd_places)

    doctor = sub.add_parser("doctor", help="check local cache health and optional upstream reachability")
    doctor.add_argument("--no-network", dest="network", action="store_false", default=True,
                        help="skip live upstream checks")
    doctor.add_argument("--timeout", type=int, default=15, help="per-check timeout in seconds")
    doctor.add_argument("--json", dest="as_json", action="store_true", help="emit JSON")
    doctor.set_defaults(func=_cmd_doctor)

    version = sub.add_parser("version", help="print version metadata")
    version.set_defaults(func=lambda _a: (print(f"pitstop {__version__}") or 0))

    return p


def _add_load_args(sp: argparse.ArgumentParser, *, geojson: bool = False) -> None:
    output = sp.add_mutually_exclusive_group()
    output.add_argument("--json", dest="as_json", action="store_true", help="emit JSON instead of a table")
    if geojson:
        output.add_argument("--geojson", dest="as_geojson", action="store_true", help="emit GeoJSON FeatureCollection")
    sp.add_argument("--refresh", action="store_true", help="bypass cache and re-download source files")
    sp.add_argument("--max-age", type=int, default=core.DEFAULT_MAX_AGE,
                    help="seconds a cached file stays fresh")
    sp.add_argument("--timeout", type=int, default=core.DEFAULT_TIMEOUT,
                    help="per-request download timeout in seconds")


def _load(args) -> core.Dataset:
    validation.validate_download(args.timeout, args.max_age)
    return core.load(refresh=args.refresh, max_age=args.max_age, timeout=args.timeout)


def _cmd_stations(args) -> int:
    from . import geocoding
    if args.self_only and args.served_only:
        print("error: --self and --served are mutually exclusive", file=sys.stderr)
        return 2
    if args.cheapest and not args.fuel.strip():
        print("error: --cheapest requires --fuel", file=sys.stderr)
        return 2

    use_near = bool(args.near.strip())
    near_lat = near_lon = 0.0
    if use_near:
        try:
            near_lat, near_lon = _parse_latlon(args.near)
        except ValueError as e:
            print(f"error: invalid --near value: {e}", file=sys.stderr)
            return 2

    validation.validate_search((near_lat, near_lon) if use_near else None, args.radius, args.limit)
    validation.validate_nonnegative(min_price=args.min_price, fresh_days=args.fresh_days,
                                    max_deviation_pct=args.max_dev_pct)
    ds = _load(args)
    comune_norm = geocoding.normalize_comune(args.comune)

    out = core.query_stations(
        ds,
        comune=comune_norm,
        provincia=args.provincia,
        brand=args.brand,
        near=(near_lat, near_lon) if use_near else None,
        radius_km=args.radius,
        fuel=args.fuel,
        exact_fuel=args.exact_fuel,
        self_only=args.self_only,
        served_only=args.served_only,
        cheapest=args.cheapest,
        min_price=args.min_price,
        max_age_days=args.fresh_days,
        max_deviation_pct=args.max_dev_pct,
        drop_outliers=args.drop_outliers,
        validate_comune=args.validate_comune,
        limit=args.limit,
    )

    query: dict = {}
    for key, val in (("comune", comune_norm or args.comune), ("provincia", args.provincia),
                     ("brand", args.brand), ("fuel", args.fuel)):
        if val.strip():
            query[key] = val
    if use_near:
        query["near"] = args.near
        query["radius_km"] = args.radius
    if args.self_only:
        query["self"] = True
    if args.exact_fuel:
        query["exact_fuel"] = True
    if args.served_only:
        query["served"] = True
    if args.cheapest:
        query["cheapest"] = True
    if args.min_price > 0:
        query["min_price"] = args.min_price
    if args.fresh_days > 0:
        query["fresh_within_days"] = args.fresh_days
    if args.max_dev_pct > 0:
        query["max_deviation_pct"] = args.max_dev_pct
    if args.drop_outliers:
        query["drop_outliers"] = True

    if args.as_json:
        return _print_stations_json(ds, out, query)
    if args.as_geojson:
        return _print_stations_geojson(ds, out, query)
    return _print_stations_table(ds, out, use_near)


def _cmd_stats(args) -> int:
    ds = _load(args)
    stats = core.fuel_stats(
        ds, fuel=args.fuel, exact_fuel=args.exact_fuel, provincia=args.provincia,
    )

    if args.as_json:
        _dump({
            "source": core.SOURCE_NAME,
            "price_extraction_date": ds.price_date,
            "generated_at": core.now_iso(),
            "freshness": ds.freshness,
            "stats": stats,
        })
        return 0

    return _print_stats_table(stats)


def _cmd_doctor(args) -> int:
    import urllib.request
    from . import overpass
    from .cache import file_metadata

    validation.validate_download(args.timeout)
    cdir = core.cache_dir()
    checks: list[dict] = []

    cache_files = {}
    for name in ("anagrafica_impianti_attivi.csv", "prezzo_alle_8.csv", "comuni_main.csv"):
        path = cdir / name
        if path.exists():
            cache_files[name] = file_metadata(path)
    checks.append({
        "name": "cache",
        "ok": True,
        "detail": f"{cdir} ({len(cache_files)}/3 datasets cached)",
    })

    if args.network:
        req = urllib.request.Request(core.PREZZO_URL, headers={"User-Agent": core.USER_AGENT}, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=args.timeout) as resp:
                status = getattr(resp, "status", 200)
            checks.append({"name": "mimit_prices", "ok": True, "detail": f"HTTP {status}", "url": core.PREZZO_URL})
        except (urllib.error.URLError, OSError) as e:
            checks.append({"name": "mimit_prices", "ok": False, "detail": str(e), "url": core.PREZZO_URL})

        overpass_errors = []
        overpass_ok = None
        for idx, ep in enumerate(overpass._endpoints()):
            status_url = (
                ep[:-len("/api/interpreter")] + "/api/status"
                if ep.endswith("/api/interpreter") else ep
            )
            req = urllib.request.Request(status_url, headers={"User-Agent": core.USER_AGENT}, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=args.timeout) as resp:
                    status = getattr(resp, "status", 200)
                detail = f"HTTP {status}"
                if idx > 0:
                    detail += f" via fallback mirror (primary failed: {overpass_errors[0]})"
                overpass_ok = {"name": "overpass", "ok": True, "detail": detail, "url": status_url}
                break
            except (urllib.error.URLError, OSError) as e:
                overpass_errors.append(f"{ep}: {e}")
        if overpass_ok is not None:
            checks.append(overpass_ok)
        else:
            checks.append({"name": "overpass", "ok": False, "detail": "; ".join(overpass_errors)})

    ok = all(c["ok"] for c in checks)
    payload = {
        "version": __version__,
        "ok": ok,
        "network_checked": args.network,
        "cache_dir": str(cdir),
        "cached_files": cache_files,
        "checks": checks,
    }
    if args.as_json:
        _dump(payload)
    else:
        print(f"pitstop {__version__}")
        for c in checks:
            mark = "OK" if c["ok"] else "FAIL"
            print(f"[{mark}] {c['name']}: {c['detail']}")
    return 0 if ok else 1


def _print_stats_table(stats: dict) -> int:
    for fuel, data in stats.items():
        print(f"\n--- {fuel.upper()} ---")
        print(f"{'PR'.ljust(4)}  {'MEDIAN'.ljust(8)}  {'MIN'.ljust(8)}  {'MAX'.ljust(8)}  {'SAMPLES'}")
        
        # Sort provinces by code
        sorted_provs = sorted(data["provinces"].items())
        for prov, p_stats in sorted_provs:
            print(f"{prov.ljust(4)}  "
                  f"{p_stats['median']:<8.3f}  "
                  f"{p_stats['min']:<8.3f}  "
                  f"{p_stats['max']:<8.3f}  "
                  f"{p_stats['count']}")
                  
        nat = data["national"]
        print(f"{'---'.ljust(4)}  {'---'.ljust(8)}  {'---'.ljust(8)}  {'---'.ljust(8)}  {'---'}")
        print(f"{'NAT'.ljust(4)}  "
              f"{nat['median']:<8.3f}  "
              f"{nat['min']:<8.3f}  "
              f"{nat['max']:<8.3f}  "
              f"{nat['count']}")
    return 0


def _cmd_chargers(args) -> int:
    from . import chargers, geocoding
    validation.validate_search(None, args.radius, args.limit)
    validation.validate_nonnegative(min_power_kw=args.min_power_kw)
    validation.validate_download(args.timeout, args.max_age)
    (lat, lon), location = geocoding.resolve_search_location(
        args.near, args.comune, args.provincia, args.comune_id,
        refresh=args.refresh, timeout=args.timeout,
    )

    min_kw = args.min_power_kw
    if args.ultra_fast:
        min_kw = max(min_kw, 150.0)
    elif args.fast:
        min_kw = max(min_kw, 50.0)

    stations, error = chargers.find_chargers(
        near=(lat, lon),
        radius_km=args.radius,
        operator=args.operator,
        socket=args.socket,
        min_power_kw=min_kw,
        free_only=args.free,
        public_only=args.public,
        refresh=args.refresh,
        timeout=args.timeout,
        max_age=args.max_age,
        limit=args.limit,
    )

    query = {"near": f"{lat},{lon}", "radius_km": args.radius}
    if args.comune:
        query["comune"] = args.comune
    if args.provincia:
        query["provincia"] = args.provincia
    if args.comune_id:
        query["comune_id"] = args.comune_id
    if args.operator:
        query["operator"] = args.operator
    if args.socket:
        query["socket"] = args.socket
    if min_kw > 0:
        query["min_power_kw"] = min_kw
    if args.free:
        query["free"] = True
    if args.public:
        query["public"] = True

    if args.as_json:
        _dump(chargers.response_envelope(stations, query, error=error, location=location))
        return 0
    if args.as_geojson:
        _dump(chargers.geojson_envelope(stations, query, error=error, location=location))
        return 0
    if error:
        # The JSON paths carry `error` in the envelope; the table has nowhere to
        # put it, so an empty or stale result set would look like a complete one.
        print(f"warning: charger data may be incomplete: {error}", file=sys.stderr)
    if location is not None:
        print(f"Search center: {location['comune']} ({location['provincia']}, "
              f"{location['comune_id']}) — {lat},{lon}")
        for warning in location["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
    return _print_chargers_table(stations)


def _cmd_places(args) -> int:
    from . import geocoding
    validation.validate_search(None, 1, args.limit)
    validation.validate_download(args.timeout)
    places = geocoding.find_municipalities(args.query, args.provincia,
                                          refresh=args.refresh, timeout=args.timeout)
    matched = len(places)
    if args.limit:
        places = places[:args.limit]
    if args.as_json:
        _dump({"source": geocoding.COMUNI_SOURCE_NAME, "source_url": geocoding.COMUNI_URL,
               "query": args.query, "count": len(places), "matched_count": matched,
               "truncated": len(places) < matched, "places": [p.to_dict() for p in places]})
    else:
        print("ISTAT   PR  MUNICIPALITY")
        for place in places:
            print(f"{place.istat_id}  {place.province:2}  {place.name}")
        print(f"\nShowing {len(places)} of {matched} matches. Use --comune-id for an exact selection.")
    return 0


def _print_chargers_table(stations) -> int:
    _print_coverage(stations)
    headers = ["DIST_KM", "OPERATOR", "MAX_KW", "PLUGS", "CAP", "FEE", "ACCESS", "NAME"]
    rows = [headers]
    for st in stations:
        plugs = ", ".join(f"{s.type}x{s.count}" for s in st.sockets[:3]) or "?"
        fee = "" if st.fee is None else ("yes" if st.fee else "no")
        rows.append([
            f"{st.distance_km:.2f}" if st.distance_km is not None else "",
            (st.operator or "?")[:24],
            f"{st.max_power_kw:g}" if st.max_power_kw is not None else "?",
            plugs[:36],
            str(st.capacity) if st.capacity is not None else "",
            fee,
            (st.access or "")[:10],
            (st.name or "")[:30],
        ])
    widths = [max(len(r[i]) for r in rows) for i in range(len(headers))]
    for r in rows:
        print("  ".join(c.ljust(widths[i]) for i, c in enumerate(r)))

    if stations:
        top = stations[0]
        print(f"\nTop result map: {core.navigation_url(top.lat, top.lon)}")

    with_tariff = sum(1 for s in stations if s.tariff_info_url)
    if with_tariff:
        print(f"\n{with_tariff}/{len(stations)} stations have an operator tariff page "
              f"(--json to see `tariff_info_url`).")
    # Unconditional: the rows least likely to carry a tariff link are those with an
    # unrecognized operator, which is where a reader most needs telling that FEE is
    # a flag and not a price.
    if stations:
        print("\nThis table reports OSM's fee yes/no flag; pitstop never reports a price per kWh.")
    # ODbL attribution belongs on every surface, not only the JSON envelope.
    from . import overpass
    print(f"\nSource: {overpass.SOURCE_NAME}.")
    freshness = getattr(stations, "freshness", {})
    if freshness.get("fetched_at"):
        print(f"Downloaded: {freshness['fetched_at']} ({freshness['cache_status']}).")
    return 0


def _cmd_fuels(args) -> int:
    ds = _load(args)
    counts: dict[str, int] = {}
    for st in ds.stations.values():
        for p in st.prices:
            counts[p.fuel] = counts.get(p.fuel, 0) + 1
    items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))

    if args.as_json:
        _dump({
            "source": core.SOURCE_NAME,
            "source_url": core.SOURCE_URL,
            "price_extraction_date": ds.price_date,
            "fuels": [{"fuel": f, "count": c} for f, c in items],
        })
        return 0

    width = max((len(f) for f, _ in items), default=4)
    print(f"{'FUEL'.ljust(width)}  PRICE ROWS")
    for f, c in items:
        print(f"{f.ljust(width)}  {c}")
    return 0


def _print_stations_json(ds: core.Dataset, stations: list[core.Station], query: dict) -> int:
    _dump(core.response_envelope(ds, stations, query))
    return 0


def _print_stations_geojson(ds: core.Dataset, stations: list[core.Station], query: dict) -> int:
    _dump(core.geojson_envelope(ds, stations, query))
    return 0


def _print_stations_table(ds: core.Dataset, stations: list[core.Station], use_near: bool) -> int:
    _print_coverage(stations)
    any_suspect = False
    any_outlier = False
    any_unscreened = False
    rows = []
    for st in stations:
        prices = st.prices or [None]
        for p in prices:
            mode = "" if p is None else ("self" if p.self_service else "served")
            fuel = "" if p is None else p.fuel
            if p is None:
                price = ""
            else:
                # Mutually exclusive by construction: `outlier` can only be set
                # once a median existed, which is what `unscreened` says it did not.
                if p.outlier:
                    mark = " ?"
                    any_outlier = True
                elif p.median_basis == "unscreened":
                    mark = " ~"
                    any_unscreened = True
                else:
                    mark = ""
                price = f"{p.price:.3f}{mark}"
            updated = "" if p is None else (p.updated[:10])
            name = st.name + (" *" if st.coordinate_suspect else "")
            if st.coordinate_suspect:
                any_suspect = True
            base = [st.brand, st.comune, st.provincia, fuel, price, mode, updated, name]
            if use_near:
                base = [f"{st.distance_km:.2f}"] + base
            rows.append(base)

    headers = (["DIST_KM"] if use_near else []) + ["BRAND", "COMUNE", "PR", "FUEL", "PRICE", "MODE", "UPDATED", "NAME"]
    rows.insert(0, headers)
    widths = [max(len(r[i]) for r in rows) for i in range(len(headers))]
    for r in rows:
        print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(r)))

    if stations:
        top = stations[0]
        print(f"\nTop result map: {core.navigation_url(top.lat, top.lon)}")

    legends = ([_OUTLIER_LEGEND] if any_outlier else []) + \
              ([_UNSCREENED_LEGEND] if any_unscreened else [])
    if legends:
        print("\n" + "\n".join(legends))
    if any_suspect:
        print("* coordinate_suspect: registry coordinate is far from the comune's other stations.")
    # Every surface must name MIMIT and the data's age; --json carries it as fields.
    print(f"\nSource: {core.SOURCE_NAME} — prices extracted {ds.price_date}, "
          f"registry {ds.registry_date}.")
    return 0


def _parse_latlon(s: str) -> tuple[float, float]:
    return validation.parse_near(s)


def _print_coverage(stations) -> None:
    coverage = getattr(stations, "coverage", None)
    if coverage is not None:
        print(f"Showing {coverage['returned_count']} of {coverage['matched_count']} "
              "matches in the downloaded data.\n")


def _dump(obj) -> None:
    json.dump(obj, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    raise SystemExit(main())

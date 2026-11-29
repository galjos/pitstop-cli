# pitstop

[![CI](https://github.com/galjos/pitstop-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/galjos/pitstop-cli/actions/workflows/ci.yml)
[![Release](https://github.com/galjos/pitstop-cli/actions/workflows/release.yml/badge.svg)](https://github.com/galjos/pitstop-cli/actions/workflows/release.yml)
[![Upstream smoke](https://github.com/galjos/pitstop-cli/actions/workflows/upstream-smoke.yml/badge.svg)](https://github.com/galjos/pitstop-cli/actions/workflows/upstream-smoke.yml)

JSON-first CLI and MCP server for Italian fuel-station prices (MIMIT *Osservaprezzi Carburanti*) and EV charging stations (OpenStreetMap Overpass). Downloads and caches the upstream CSVs/queries locally, joins them, screens outlier prices and suspect coordinates, and outputs JSON, GeoJSON, or a table.

Unofficial community project, not affiliated with or endorsed by MIMIT. Every output includes source and extraction-date provenance.

## Install

Requires Python ≥ 3.10. Zero third-party runtime dependencies. Package name on PyPI: `pitstop-cli`; binary: `pitstop`.

```bash
pipx install pitstop-cli
uv tool install pitstop-cli
uvx --from pitstop-cli pitstop --help
```

With the optional MCP server (`pitstop-mcp`):

```bash
pipx install "pitstop-cli[mcp]"
pitstop-mcp
```

From a source checkout:

```bash
PYTHONPATH=src python3 -m pitstop --help
```

## Usage

```bash
# Check cache and upstream reachability
pitstop doctor

# Discover exact fuel names in the dataset
pitstop fuels

# Cheapest fresh ordinary diesel in a municipality
pitstop stations --comune Rome --fuel Gasolio --exact-fuel --cheapest --min-price 1.2 --fresh-within-days 90 --drop-outliers --limit 5

# Self-service petrol within 5 km of a coordinate, as JSON
pitstop stations --near 46.498,11.354 --radius 5 --fuel Benzina --self --json

# Fast public CCS chargers (≥50 kW) near Bolzano
pitstop chargers --comune Bozen --radius 5 --socket ccs --fast --public --json

# Disambiguate duplicate municipality names
pitstop places Livo --json
pitstop chargers --comune Livo --provincia TN --json
pitstop chargers --comune-id 021008 --radius 5 --fast --json
```

International city names (`Rome`, `Milan`, `Bozen`, `Mailand`, `Venise`, etc.) resolve automatically. Distances and radii are straight-line, not driving distances.

### Flags & Caching

- **`stations`:** `--comune`, `--provincia`, `--brand`, `--near "lat,lon"`, `--radius` (`--radius-km`), `--fuel` (comma-separated substring; add `--exact-fuel` for exact match), `--self`/`--served`, `--cheapest` (needs `--fuel`; ties broken by distance), `--min-price`, `--fresh-within-days` (`--max-age-days`), `--max-deviation-pct`, `--drop-outliers`, `--no-comune-validate`, `--limit` (`0` = all), `--json`/`--geojson`.
- **`stats`:** `--fuel` (comma-separated), `--exact-fuel`, `--provincia` (comma-separated 2-letter codes; national baseline stays Italy-wide), `--json`.
- **`chargers`:** `--near`, `--comune`, `--provincia`, `--comune-id`, `--radius` (`--radius-km`), `--operator`, `--socket`, `--min-power` (`--min-power-kw`; checked against the matching socket when `--socket` is set), `--fast` (≥50 kW), `--ultra-fast` (≥150 kW), `--free` (`--free-only`), `--public` (`--public-only`), `--limit`, `--json`/`--geojson`.
- **Caching:** Stored under `$XDG_CACHE_HOME/pitstop` (default `~/.cache/pitstop`). Default TTLs: 24h (MIMIT), 7d (Overpass), 30d (municipality reference). Override with `--refresh`, `--max-age` (`0` = any age), and `--timeout`. Overpass falls back to a mirror on failure and respects `PITSTOP_OVERPASS_URL`.

## Data Scope & Quality

- **Fuel freshness:** Daily data as of ~08:00 the day before `price_extraction_date`, Italy only. Not real-time.
- **Placeholders & staleness:** Operators sometimes publish placeholder values (e.g. `1.000`) or years-old updates. Use `--min-price` (e.g. `1.2`, skip for `GPL`) and `--fresh-within-days` (also excludes missing, unparseable, and future timestamps).
- **Outlier screening:** Every price carries `median_basis`. A `screened` price includes `regional_median`, `deviation_pct`, and optional `outlier: true` when >15% below its `(fuel, provincia)` median or below the Tukey lower fence (Q1−1.5·IQR). Pass `--drop-outliers` to remove them. An `unscreened` price sits in a bucket with too few samples for a median, so no outlier check ran on it (marked `~` in tables). Check the JSON `quality` block for counts.
- **Coordinates:** Mis-geocoded stations (>30 km from cluster centroid or [opendatasicilia/comuni-italiani](https://github.com/opendatasicilia/comuni-italiani)) are flagged `coordinate_suspect` (`*` in tables) and filtered from `--near`. Pass `--no-comune-validate` to disable the reference cross-check.
- **EV chargers:** Resolved from OSM via Overpass; municipality lookups use the ISTAT-linked OSM `admin_centre` node and emit `location` provenance/warnings. Ambiguous names require `--provincia` or `--comune-id`. `pitstop` parses OSM's `fee` yes/no flag and never returns per-kWh prices; recognized operators include a `tariff_info_url`.

## MCP Server

Exposes six read-only tools (`list_fuels`, `find_stations`, `find_cheapest`, `find_chargers`, `find_places`, `get_stats`) returning structured JSON alongside text, reusing parsed fuel files and statistics until the cache changes.

```json
{ "mcpServers": { "pitstop": { "command": "pitstop-mcp" } } }
```

## Automation Contract

- `stdout` is data; `stderr` is diagnostics. Non-interactive.
- Exit codes: `0` success, `1` runtime error, `2` usage error.
- JSON envelopes include `source`, extraction/generation dates, `query`, `count`, `coverage` (`fetched_count`, `matched_count`, `returned_count`, `truncated`), `freshness` (`fetched_at`, `age_seconds`, and charger `cache_status`), `quality` (fuel), `location` (municipality chargers), `error` (degraded Overpass), and `disclaimer`. GeoJSON places these under `metadata`.
- Agent skill: [skills/pitstop/SKILL.md](skills/pitstop/SKILL.md). Command recipes: [evals/agent/recipes.json](evals/agent/recipes.json).

## Development

```bash
pip install -e ".[dev]"
pytest -q
python scripts/smoke-installed.py
```

Current line: `v1.4.x` (see [CHANGELOG.md](CHANGELOG.md)).

## Data Sources

- Fuel stations & prices: **MIMIT Osservaprezzi Carburanti** ([open data](https://www.mimit.gov.it/it/open-data/elenco-dataset/carburanti-prezzi-praticati-e-anagrafica-degli-impianti)).
- Municipality reference: **opendatasicilia/comuni-italiani** (ISTAT-derived).
- EV chargers: **OpenStreetMap** via Overpass API (© OpenStreetMap contributors, ODbL).

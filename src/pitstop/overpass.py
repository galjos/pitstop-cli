"""Thin Overpass-API client with on-disk caching. Used by `chargers.py` to
fetch OpenStreetMap charging-station nodes. Standard library only.

OSM data is licensed ODbL — `pitstop` runtime-fetches only and attributes the
source in its output. No redistribution."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .cache import fetch_bytes, file_metadata, write_atomic
from .validation import validate_download
from .version import __version__

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
OVERPASS_FALLBACK_URL = "https://overpass.kumi.systems/api/interpreter"
SOURCE_NAME = "OpenStreetMap (via Overpass API)"
SOURCE_URL = "https://www.openstreetmap.org/copyright"

DEFAULT_MAX_AGE = 7 * 24 * 60 * 60  # 7 days — charger metadata moves slowly
DEFAULT_TIMEOUT = 60


def _endpoints() -> list[str]:
    custom = os.environ.get("PITSTOP_OVERPASS_URL", "").strip()
    if custom:
        return [custom]
    return [OVERPASS_URL, OVERPASS_FALLBACK_URL]


def _cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    d = Path(base) / "pitstop" / "overpass"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_key(query: str) -> str:
    return hashlib.sha256(query.encode("utf-8")).hexdigest()[:24]


def fetch_elements(
    query: str,
    *,
    refresh: bool = False,
    max_age: int = DEFAULT_MAX_AGE,
    timeout: int = DEFAULT_TIMEOUT,
    metadata: dict | None = None,
) -> tuple[list[dict], str | None]:
    """Run an Overpass QL query and return (elements, error_msg).

    error_msg is None on success, or a string describing the failure.
    If a failure occurs but a stale cache exists, elements are returned
    from cache and error_msg is still set. Optional metadata receives the fetch
    timestamp, cache age, and cache status for this response."""
    validate_download(timeout, max_age)
    path = _cache_dir() / f"{_cache_key(query)}.json"
    try:
        cached_data = path.read_bytes()
    except OSError:
        cached_data = b""
    cache_valid = _unusable_reason(cached_data) is None
    cached = _elements_of(cached_data) if cache_valid else []
    if metadata is not None:
        metadata.clear()
    def describe(status: str, from_cache: bool = True) -> None:
        if metadata is not None:
            metadata.update(file_metadata(path, status) if from_cache and path.exists()
                            else {"cache_status": status})

    if not refresh and cache_valid:
        if max_age <= 0 or (time.time() - path.stat().st_mtime) < max_age:
            describe("hit")
            return cached, None

    headers = {"User-Agent": f"pitstop/{__version__} (https://github.com/galjos/pitstop-cli)"}
    body = query.encode("utf-8")
    endpoints = _endpoints()
    last_error: str | None = None
    best_partial: list[dict] = []
    for idx, url in enumerate(endpoints):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        attempts = 3 if idx == 0 else 1
        try:
            data = fetch_bytes(req, timeout, attempts=attempts)
        except (urllib.error.URLError, OSError) as e:
            last_error = str(e)
            if isinstance(e, urllib.error.HTTPError) and 400 <= e.code < 500 and e.code != 429:
                break
            continue

        # Overpass reports runtime failures as HTTP 200 with a `remark`.
        err = _unusable_reason(data)
        if err is None:
            write_atomic(path, data)
            describe("miss")
            return _read(path), None

        last_error = err
        partial = _elements_of(data)
        if len(partial) > len(best_partial):
            best_partial = partial

    if cache_valid:
        print(f"pitstop: Overpass fetch failed ({last_error}); using stale cache",
              file=sys.stderr)
        describe("stale_fallback", True)
        return cached, last_error
    if best_partial:
        print(f"pitstop: Overpass returned no usable data ({last_error}); "
              f"returning {len(best_partial)} partial element(s), not cached",
              file=sys.stderr)
        describe("partial", False)
        return best_partial, last_error
    print(f"pitstop: Overpass fetch failed ({last_error}); no data available",
          file=sys.stderr)
    describe("unavailable", False)
    return [], last_error


# Overpass also emits benign remarks, so match failure wording, not the key itself.
_ERROR_REMARK_MARKERS = ("error", "timed out", "timeout", "out of memory", "exceeded")


def _unusable_reason(data: bytes) -> str | None:
    """Why this response body must not be cached, or None if it is usable."""
    try:
        parsed = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return f"response was not valid JSON: {e}"
    if not isinstance(parsed, dict):
        return "response was not a JSON object"
    if not isinstance(parsed.get("elements"), list) or any(
        not isinstance(element, dict) for element in parsed["elements"]
    ):
        return "response did not contain a valid elements list"
    remark = str(parsed.get("remark", "")).strip()
    if remark and any(m in remark.lower() for m in _ERROR_REMARK_MARKERS):
        return f"Overpass remark: {remark}"
    return None


def _elements_of(data: bytes) -> list[dict]:
    """Elements carried by a response body, or [] if it has none or does not parse."""
    try:
        parsed = json.loads(data)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return []
    elements = parsed.get("elements") if isinstance(parsed, dict) else None
    return [element for element in elements if isinstance(element, dict)] if isinstance(elements, list) else []


def _read(path: Path) -> list[dict]:
    try:
        data = path.read_bytes()
        if _unusable_reason(data) is not None:
            return []
        return _elements_of(data)
    except OSError:
        return []

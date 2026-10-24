"""Time zone of a professor's institution, from the system time zone database (no extra packages).

One-zone countries are a lookup. For countries with several zones (Canada, Australia, Russia, Spain
with the Canaries, ...) the institution's region, city or coordinates from OpenAlex pick the zone.
"""

from __future__ import annotations

import math
import os
import re
import zoneinfo
from datetime import datetime, timezone, tzinfo
from functools import lru_cache
from pathlib import Path

from .textutil import ascii_fold

# Zone used for a multi-zone country when nothing better is known (zone.tab lists them east to west).
MAIN_ZONE = {
    "AR": "America/Argentina/Buenos_Aires", "AU": "Australia/Sydney", "BR": "America/Sao_Paulo",
    "CA": "America/Toronto", "CL": "America/Santiago", "ES": "Europe/Madrid", "ID": "Asia/Jakarta",
    "KZ": "Asia/Almaty", "MX": "America/Mexico_City", "NZ": "Pacific/Auckland", "PT": "Europe/Lisbon",
    "RU": "Europe/Moscow", "UA": "Europe/Kyiv", "US": "America/New_York",
}

# Region names as OpenAlex writes them (lowercase, ascii) for countries whose zone borders follow regions.
REGION_ZONES = {
    "CA": {
        "ontario": "America/Toronto", "quebec": "America/Toronto", "british columbia": "America/Vancouver",
        "alberta": "America/Edmonton", "saskatchewan": "America/Regina", "manitoba": "America/Winnipeg",
        "nova scotia": "America/Halifax", "new brunswick": "America/Moncton",
        "prince edward island": "America/Halifax", "newfoundland": "America/St_Johns",
        "yukon": "America/Whitehorse", "northwest territories": "America/Edmonton", "nunavut": "America/Iqaluit",
    },
    "AU": {
        "new south wales": "Australia/Sydney", "australian capital territory": "Australia/Sydney",
        "victoria": "Australia/Melbourne", "queensland": "Australia/Brisbane", "south australia": "Australia/Adelaide",
        "western australia": "Australia/Perth", "tasmania": "Australia/Hobart", "northern territory": "Australia/Darwin",
    },
    "US": {
        **dict.fromkeys(("connecticut", "delaware", "district of columbia", "washington dc", "florida", "georgia",
                         "maine", "maryland", "massachusetts", "new hampshire", "new jersey", "new york",
                         "north carolina", "ohio", "pennsylvania", "rhode island", "south carolina", "vermont",
                         "virginia", "west virginia"), "America/New_York"),
        "michigan": "America/Detroit", "indiana": "America/Indiana/Indianapolis",
        "kentucky": "America/Kentucky/Louisville",
        **dict.fromkeys(("alabama", "arkansas", "illinois", "iowa", "kansas", "louisiana", "minnesota",
                         "mississippi", "missouri", "nebraska", "north dakota", "oklahoma", "south dakota",
                         "tennessee", "texas", "wisconsin"), "America/Chicago"),
        **dict.fromkeys(("colorado", "montana", "new mexico", "utah", "wyoming"), "America/Denver"),
        "idaho": "America/Boise", "arizona": "America/Phoenix",
        **dict.fromkeys(("california", "nevada", "oregon", "washington"), "America/Los_Angeles"),
        "alaska": "America/Anchorage", "hawaii": "Pacific/Honolulu",
    },
    "RU": {"tatarstan": "Europe/Moscow", "nizhny novgorod": "Europe/Moscow", "chuvash": "Europe/Moscow"},
}

# Cities the nearest-zone-city guess gets wrong (Kazan is closer to Ulyanovsk, which is an hour ahead).
CITY_ZONES = {
    "RU": {"kazan": "Europe/Moscow", "innopolis": "Europe/Moscow", "nizhny novgorod": "Europe/Moscow",
           "nizhniy novgorod": "Europe/Moscow", "cheboksary": "Europe/Moscow"},
}

_COORD_RE = re.compile(r"^([+-])(\d{2})(\d{2})(\d{2})?([+-])(\d{3})(\d{2})(\d{2})?$")


class TimeZoneDataError(RuntimeError):
    pass


def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z]+", " ", ascii_fold(text or "").lower()).strip()


def _coordinate(sign: str, deg: str, minutes: str, seconds: str | None) -> float:
    value = int(deg) + int(minutes) / 60 + int(seconds or 0) / 3600
    return -value if sign == "-" else value


def _zone_tab_text() -> str:
    for base in zoneinfo.TZPATH:
        path = Path(base) / "zone.tab"
        if path.exists():
            return path.read_text(encoding="utf-8")
    try:  # the tzdata package from pip, if the system has no database
        from importlib.resources import files
        return files("tzdata").joinpath("zoneinfo", "zone.tab").read_text(encoding="utf-8")
    except (ImportError, OSError, ModuleNotFoundError):
        raise TimeZoneDataError("no time zone database found (zone.tab); install tzdata: pip install tzdata") from None


@lru_cache(maxsize=1)
def zone_table() -> dict[str, list[tuple[str, float, float]]]:
    """country code -> [(zone, latitude, longitude of its reference city)] from zone.tab."""
    table: dict[str, list[tuple[str, float, float]]] = {}
    for line in _zone_tab_text().splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        match = _COORD_RE.match(parts[1])
        if not match:
            continue
        lat = _coordinate(*match.group(1, 2, 3, 4))
        lon = _coordinate(*match.group(5, 6, 7, 8))
        table.setdefault(parts[0].upper(), []).append((parts[2], lat, lon))
    return table


@lru_cache(maxsize=None)
def _offsets(zone: str) -> tuple:
    """UTC offsets in January and July, so zones that differ only in name compare equal."""
    tz = zoneinfo.ZoneInfo(zone)
    year = datetime.now().year
    return tuple(datetime(year, month, 15, 12, tzinfo=tz).utcoffset() for month in (1, 7))


def is_multizone(code: str | None) -> bool:
    zones = zone_table().get((code or "").upper(), [])
    return len({_offsets(z) for z, _, _ in zones}) > 1


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def zone_for(code: str | None, *, city: str | None = None, region: str | None = None,
             lat: float | None = None, lon: float | None = None) -> tuple[str, str]:
    """(IANA zone, how it was chosen) for an institution in country `code`."""
    code = (code or "").upper()
    zones = zone_table().get(code)
    if not zones:
        return "UTC", "unknown country, so UTC"
    main = MAIN_ZONE.get(code, zones[0][0])
    if not is_multizone(code):
        return main, "country"
    city_key, region_key = _norm(city), _norm(region)
    if city_key in CITY_ZONES.get(code, {}):
        return CITY_ZONES[code][city_key], f"city {city}"
    if region_key:
        for name, zone in REGION_ZONES.get(code, {}).items():
            if region_key == name or name in region_key:
                return zone, f"region {region}"
    if lat is not None and lon is not None:
        zone = min(zones, key=lambda z: _distance_km(lat, lon, z[1], z[2]))[0]
        return zone, f"nearest zone city to {city or 'the institution'}"
    return main, "main zone of the country"


def local_zone() -> tzinfo:
    """This computer's own time zone (TZ variable, then /etc/localtime, then the fixed current offset)."""
    name = os.environ.get("TZ", "").lstrip(":")
    candidates = [name] if name else []
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            candidates.append(target.split("zoneinfo/", 1)[1])
    except OSError:
        pass
    for candidate in candidates:
        try:
            return zoneinfo.ZoneInfo(candidate)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            continue
    return datetime.now(timezone.utc).astimezone().tzinfo

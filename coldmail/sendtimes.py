"""send_times.txt: per-country send windows (professor's local time), weekends and public holidays.

[times]     place, place, ... | best window | second window | weekend days
[holidays]  place, place, ... | dates

A place is a country, a continent, `default` (times) or `all` (holidays). For times a country line
beats its continent line, which beats `default`. Holidays add up: all + continent + country.
Dates: MM-DD (every year), YYYY-MM-DD, ranges a..b (12-21..01-04 wraps over New Year), easter+N or
easter-N (western Easter), orthodox+N (Orthodox Easter), and mon@MM-DD = the first Monday on or after
that date (mon@05-25 is the last Monday of May). Any weekday works: thu@11-22, fri@06-19.

A queued email may also carry its own rule (`custom_rule`): a bot that wants, say, Tuesday to Friday 10:00-11:00
for its emails writes that into each email's details. Holidays still come from the email's country.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, time, timedelta
from functools import lru_cache
from pathlib import Path

from . import geo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class SendTimesError(ValueError):
    pass


@dataclass(frozen=True)
class Window:
    start: time
    end: time

    def __str__(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M}"


@dataclass(frozen=True)
class Rule:
    place: str
    best: Window
    second: Window | None
    weekend: frozenset  # weekday numbers, Monday = 0


def parse_clock(text: str) -> time:
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", text.strip())
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise SendTimesError(f"'{text.strip()}' is not a time like 09:30")
    return time(int(match.group(1)), int(match.group(2)))


def parse_window(text: str) -> Window:
    start, sep, end = text.partition("-")
    if not sep:
        raise SendTimesError(f"'{text.strip()}' is not a window like 09:30-11:00")
    window = Window(parse_clock(start), parse_clock(end))
    if window.start >= window.end:
        raise SendTimesError(f"window '{text.strip()}' ends before it starts")
    return window


def parse_hours(text: str) -> list[tuple[time, time]]:
    """Comma-separated HH:MM-HH:MM ranges; a range may run past midnight (22:00-02:00)."""
    ranges = []
    for part in (text or "").split(","):
        if not part.strip():
            continue
        start, sep, end = part.partition("-")
        if not sep:
            raise SendTimesError(f"'{part.strip()}' is not a range like 07:00-23:30")
        a, b = parse_clock(start), parse_clock(end)
        if a == b:
            raise SendTimesError(f"range '{part.strip()}' is empty")
        ranges.append((a, b))
    return ranges


def easter(year: int) -> date:
    """Western Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def orthodox_easter(year: int) -> date:
    """Orthodox Easter Sunday (Meeus' Julian algorithm, moved to the Gregorian calendar)."""
    a, b, c = year % 4, year % 7, year % 19
    d = (19 * c + 15) % 30
    e = (2 * a + 4 * b - d + 34) % 7
    month, day = divmod(d + e + 114, 31)
    return date(year, month, day + 1) + timedelta(days=year // 100 - year // 400 - 2)


_MD = r"(\d{2})-(\d{2})"


def _month_day(text: str) -> tuple[int, int] | None:
    match = re.fullmatch(_MD, text)
    if not match:
        return None
    month, day = int(match.group(1)), int(match.group(2))
    date(2024, month, day)  # raises ValueError for 13-01 or 02-30
    return month, day


def _full_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else None
    except ValueError:
        raise SendTimesError(f"'{text}' is not a real date") from None


def parse_holiday(token: str):
    """Turns one holiday token into a test function date -> bool."""
    token = token.strip().lower()
    try:
        if ".." in token:
            left, right = (t.strip() for t in token.split("..", 1))
            a, b = _full_date(left), _full_date(right)
            if a and b:
                if b < a:
                    raise SendTimesError(f"range '{token}' ends before it starts")
                return lambda d: a <= d <= b
            ma, mb = _month_day(left), _month_day(right)
            if ma and mb:
                if ma <= mb:
                    return lambda d: ma <= (d.month, d.day) <= mb
                return lambda d: (d.month, d.day) >= ma or (d.month, d.day) <= mb
            raise SendTimesError(f"range '{token}' must use two MM-DD or two YYYY-MM-DD dates")
        full = _full_date(token)
        if full:
            return lambda d: d == full
        md = _month_day(token)
        if md:
            return lambda d: (d.month, d.day) == md
        match = re.fullmatch(r"(easter|orthodox)\s*(?:([+-])\s*(\d{1,3}))?", token)
        if match:
            base = easter if match.group(1) == "easter" else orthodox_easter
            shift = int(match.group(3) or 0) * (-1 if match.group(2) == "-" else 1)
            return lambda d: d == base(d.year) + timedelta(days=shift)
        match = re.fullmatch(r"(mon|tue|wed|thu|fri|sat|sun)@" + _MD, token)
        if match:
            weekday, month, day = DAYS.index(match.group(1)), int(match.group(2)), int(match.group(3))
            date(2023, month, day)  # not a leap year, so mon@02-29 is refused here and not in 2027

            def on_or_after(d: date) -> bool:
                start = date(d.year, month, day)
                return d == start + timedelta(days=(weekday - start.weekday()) % 7)
            return on_or_after
    except ValueError as err:
        if isinstance(err, SendTimesError):
            raise
        raise SendTimesError(f"'{token}' is not a real date") from None
    raise SendTimesError(f"cannot read holiday '{token}' (use MM-DD, YYYY-MM-DD, a..b, easter+N, mon@MM-DD)")


def parse_days(text: str) -> frozenset:
    """'tue,wed,thu,fri' or 'tue-fri' -> weekday numbers (Monday = 0)."""
    found = set()
    for part in (text or "").lower().replace(" ", "").split(","):
        if not part:
            continue
        first, sep, last = part.partition("-")
        if first not in DAYS or (sep and last not in DAYS):
            raise SendTimesError(f"'{part}' is not a day or a range of days like tue-fri")
        a = DAYS.index(first)
        b = DAYS.index(last) if sep else a
        found.update(range(a, b + 1) if a <= b else list(range(a, 7)) + list(range(0, b + 1)))
    if not found:
        raise SendTimesError("no sending days given")
    return frozenset(found)


@lru_cache(maxsize=64)
def _custom(best: str, second: str, days: str) -> Rule:
    allowed = parse_days(days)
    return Rule("own", parse_window(best), parse_window(second) if second and second != "-" else None,
                frozenset(range(7)) - allowed)


def custom_rule(spec) -> Rule:
    """An email's own rule: {"best": "10:00-11:00", "second": "" or a window, "days": "tue-fri"}. The days are the
    ones it may go out on; every other day counts as its weekend."""
    if not isinstance(spec, dict) or not spec.get("best"):
        raise SendTimesError("an email's own send window needs at least 'best' (like 10:00-11:00)")
    return _custom(str(spec["best"]), str(spec.get("second") or ""), str(spec.get("days") or "mon-fri"))


def describe_rule(rule: Rule) -> str:
    days = [DAYS[d] for d in range(7) if d not in rule.weekend]
    span = (f"{days[0]}-{days[-1]}" if len(days) > 2 and tuple(days) == DAYS[DAYS.index(days[0]):DAYS.index(days[-1]) + 1]
            else ",".join(days))
    return f"{span} {rule.best}" + (f" or {rule.second}" if rule.second else "")


def _places(cell: str) -> list[str]:
    places = [p.strip().lower() for p in cell.split(",") if p.strip()]
    if not places:
        raise SendTimesError("the line names no place")
    return places


def _resolve_place(name: str) -> tuple[str, tuple[str, ...]]:
    """('country', (code,)) or ('continent', names...)."""
    try:
        return "country", (geo.resolve_country(name),)
    except ValueError:
        try:
            return "continent", geo.resolve_continents(name)
        except ValueError:
            raise SendTimesError(f"'{name.strip()}' is neither a country nor a continent "
                                 "(see python3 run.py --list-countries)") from None


class SendTimes:
    def __init__(self, path: Path):
        self.path = path
        self.default = Rule("default", Window(time(9, 30), time(11, 30)), Window(time(14, 0), time(15, 30)),
                            frozenset({5, 6}))
        self.country_rules: dict[str, Rule] = {}
        self.continent_rules: dict[str, Rule] = {}
        self.holidays_all: list = []
        self.country_holidays: dict[str, list] = {}
        self.continent_holidays: dict[str, list] = {}

    @classmethod
    def load(cls, path: Path) -> "SendTimes":
        if not path.exists():
            raise SendTimesError(f"send times file not found: {path}")
        times = cls(path)
        section = None
        for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if line.lower() in ("[times]", "[holidays]"):
                section = line.lower()[1:-1]
                continue
            try:
                if section == "times":
                    times._add_times(line)
                elif section == "holidays":
                    times._add_holidays(line)
                else:
                    raise SendTimesError("put lines under a [times] or [holidays] heading")
            except SendTimesError as err:
                raise SendTimesError(f"{path.name} line {number}: {err}") from None
        return times

    def _add_times(self, line: str) -> None:
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 2:
            raise SendTimesError("expected: place | best window | second window | weekend")
        best = parse_window(cells[1])
        second = parse_window(cells[2]) if len(cells) > 2 and cells[2] and cells[2] != "-" else None
        weekend_text = cells[3] if len(cells) > 3 and cells[3] else "sat,sun"
        weekend = set()
        for day in weekend_text.lower().replace(" ", "").split(","):
            if day not in DAYS:
                raise SendTimesError(f"weekend day '{day}' should be one of {', '.join(DAYS)}")
            weekend.add(DAYS.index(day))
        if len(weekend) >= 7:
            raise SendTimesError("every day cannot be a weekend")
        for place in _places(cells[0]):
            rule = Rule(place, best, second, frozenset(weekend))
            if place == "default":
                self.default = rule
                continue
            kind, keys = _resolve_place(place)
            target = self.country_rules if kind == "country" else self.continent_rules
            for key in keys:
                target[key] = rule

    def _add_holidays(self, line: str) -> None:
        places, sep, dates = line.partition("|")
        if not sep:
            raise SendTimesError("expected: place | dates")
        tests = [parse_holiday(t) for t in dates.split(",") if t.strip()]
        for place in _places(places):
            if place in ("all", "default"):
                self.holidays_all += tests
                continue
            kind, keys = _resolve_place(place)
            target = self.country_holidays if kind == "country" else self.continent_holidays
            for key in keys:
                target.setdefault(key, []).extend(tests)

    def rule(self, code: str | None) -> Rule:
        code = (code or "").upper()
        if code in self.country_rules:
            return self.country_rules[code]
        return self.continent_rules.get(geo.continent_of(code) or "", self.default)

    def is_holiday(self, code: str | None, day: date) -> bool:
        code = (code or "").upper()
        tests = (self.holidays_all + self.continent_holidays.get(geo.continent_of(code) or "", [])
                 + self.country_holidays.get(code, []))
        return any(test(day) for test in tests)

    def is_day_off(self, code: str | None, day: date, rule: Rule | None = None) -> bool:
        return day.weekday() in (rule or self.rule(code)).weekend or self.is_holiday(code, day)

    def is_last_workday(self, code: str | None, day: date, rule: Rule | None = None) -> bool:
        """True for the day before the weekend (Friday, or Thursday where the weekend is Fri-Sat)."""
        weekend = (rule or self.rule(code)).weekend
        return day.weekday() not in weekend and (day.weekday() + 1) % 7 in weekend

    def describe(self) -> str:
        return (f"{len(self.country_rules)} countries and {len(self.continent_rules)} continents with their own "
                f"windows; default {self.default.best} then {self.default.second or '-'} ({self.path.name})")


@lru_cache(maxsize=8)
def _cached(path: str, mtime: float) -> SendTimes:
    return SendTimes.load(Path(path))


def load_send_times(path: Path) -> SendTimes:
    """Loads send_times.txt, reloading it when the file changes."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        raise SendTimesError(f"send times file not found: {path}") from None
    return _cached(str(path), mtime)

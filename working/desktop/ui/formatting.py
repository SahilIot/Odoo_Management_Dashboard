from __future__ import annotations

import re
from datetime import date, datetime, timedelta

IST = timedelta(hours=5, minutes=30)
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_STAMP = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?: (\d{2}:\d{2} IST(?: \*)?))?$")


def split_stamp(text: str) -> tuple[str, str]:
    m = _STAMP.match(text)
    if m is None or not 1 <= int(m[2]) <= 12:
        return text, ""
    return f"{int(m[3])} {MONTHS[int(m[2]) - 1]} {m[1]}", m[4] or ""


def long_date(day: date) -> str:
    return f"{DAYS[day.weekday()]}, {day.day} {MONTHS[day.month - 1]} {day.year}"


def parse_utc(iso_utc: str | None) -> datetime | None:
    if not isinstance(iso_utc, str):
        return None
    try:
        return datetime.strptime(iso_utc, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def stamp_ist(iso_utc: str | None) -> str | None:
    moment = parse_utc(iso_utc)
    if moment is None:
        return None
    moment += IST
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}, {moment:%H:%M} IST"

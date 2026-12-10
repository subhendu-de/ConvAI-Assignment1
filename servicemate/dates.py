"""Session clock and deterministic date/time parsing.

The LLM extracts slots, but dates are the most common source of wrong bookings, so code re-checks them:
every date or time the LLM returns must match what the resident actually wrote (see nlu.py).
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta

WEEKDAYS = {"monday": 0, "mon": 0, "tuesday": 1, "tue": 1, "tues": 1, "wednesday": 2, "wed": 2,
            "thursday": 3, "thu": 3, "thur": 3, "thurs": 3, "friday": 4, "fri": 4, "saturday": 5,
            "sat": 5, "sunday": 6, "sun": 6}
MONTHS = {"january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3, "april": 4, "apr": 4,
          "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7, "august": 8, "aug": 8, "september": 9,
          "sep": 9, "sept": 9, "october": 10, "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12}
NOT_A_DATE_AFTER = {"birthday", "anniversary", "floor", "time", "grade", "class", "standard", "year", "place",
                    "row", "block", "wedding", "attempt", "person", "guest"}
AMBIGUOUS_WORDS = {"sat", "sun", "mar", "wed", "may"}

_ORD = r"(\d{1,2})(?:st|nd|rd|th)"
_ORD_OPT = r"(\d{1,2})(?:st|nd|rd|th)?"
_WD = "|".join(sorted(WEEKDAYS, key=len, reverse=True))
_MON = "|".join(sorted(MONTHS, key=len, reverse=True))

_PATTERNS = [
    ("iso", re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")),
    # ServiceMate's own format, "Sat 12 Dec 2026": one date, not a weekday plus a date.
    ("weekday_full", re.compile(rf"\b(?:{_WD})\.?,?\s+(\d{{1,2}})\s+({_MON})\.?,?\s+(\d{{4}})\b", re.I)),
    ("day_month", re.compile(rf"\b{_ORD_OPT}\s+(?:of\s+)?({_MON})\b\.?(?:,?\s+(\d{{4}}))?", re.I)),
    ("month_day", re.compile(rf"\b({_MON})\.?\s+{_ORD_OPT}\b(?:,?\s+(\d{{4}}))?", re.I)),
    ("weekday_day", re.compile(rf"\b(?:(?:this|next|coming)\s+)?({_WD})\s+(?:the\s+)?{_ORD}", re.I)),
    ("relative", re.compile(r"\b(day after tomorrow|tomorrow|today|tonight)\b", re.I)),
    # A weekday inside a range such as "Mon-Sat 10:00-18:00" (office hours) is not a date.
    ("weekday", re.compile(rf"\b(?:(this|next|coming)\s+)?(?<![-–])({_WD})\b(?![-–])", re.I)),
    ("the_day", re.compile(rf"\b(?:on\s+)?the\s+{_ORD}", re.I)),
    ("ordinal", re.compile(rf"\b{_ORD}\b", re.I)),
]


class FrozenClock:
    """Every session runs at a fixed date-time so that 'this Saturday' resolves the same way on every run."""

    def __init__(self, start: datetime):
        self._now = start

    def now(self) -> datetime:
        return self._now

    def today(self) -> date:
        return self._now.date()


def _day_of_month(day: int, today: date) -> date | None:
    """'the 12th' means the next 12th on or after today."""
    year, month = today.year, today.month
    for _ in range(2):
        try:
            candidate = date(year, month, day)
        except ValueError:
            candidate = None
        if candidate and candidate >= today:
            return candidate
        month, year = (1, year + 1) if month == 12 else (month + 1, year)
    return None


def _weekday(name: str, prefix: str | None, today: date) -> date:
    delta = (WEEKDAYS[name.lower()] - today.weekday()) % 7
    if delta == 0 and (prefix or "").lower() != "this":
        delta = 7
    return today + timedelta(days=delta)


def _resolve(kind: str, m: re.Match, today: date) -> date | None:
    try:
        if kind == "iso":
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if kind == "weekday_full":
            return date(int(m.group(3)), MONTHS[m.group(2).lower()], int(m.group(1)))
        if kind in ("day_month", "month_day"):
            if kind == "day_month":
                day, mon, year = m.group(1), m.group(2), m.group(3)
            else:
                mon, day, year = m.group(1), m.group(2), m.group(3)
            if mon.lower() in AMBIGUOUS_WORDS and not mon[0].isupper():
                return None
            d = date(int(year) if year else today.year, MONTHS[mon.lower()], int(day))
            if not year and d < today:
                d = date(d.year + 1, d.month, d.day)
            return d
        if kind == "weekday_day":
            return _day_of_month(int(m.group(2)), today)
        if kind == "relative":
            word = m.group(1).lower()
            return today + timedelta(days={"today": 0, "tonight": 0, "tomorrow": 1, "day after tomorrow": 2}[word])
        if kind == "weekday":
            if m.group(2).lower() in AMBIGUOUS_WORDS and not m.group(2)[0].isupper():
                return None
            return _weekday(m.group(2), m.group(1), today)
        if kind in ("the_day", "ordinal"):
            return _day_of_month(int(m.group(1)), today)
    except (ValueError, KeyError):
        return None
    return None


def find_dates(text: str, today: date) -> list[date]:
    """All date expressions in the text, in order of appearance (the longest match wins on overlaps)."""
    candidates = []
    for priority, (kind, pattern) in enumerate(_PATTERNS):
        for m in pattern.finditer(text):
            if kind in ("ordinal", "the_day"):
                following = text[m.end():].strip().split(" ", 1)[0].lower().strip(".,!?'s")
                if following in NOT_A_DATE_AFTER:
                    continue
            resolved = _resolve(kind, m, today)
            if resolved:
                candidates.append((m.start(), m.end(), priority, resolved))
    chosen: list[tuple[int, int, int, date]] = []
    for cand in sorted(candidates, key=lambda c: (-(c[1] - c[0]), c[2])):
        if all(cand[1] <= c[0] or cand[0] >= c[1] for c in chosen):
            chosen.append(cand)
    return [c[3] for c in sorted(chosen)]


def find_calendar_dates(text: str, today: date) -> list[date]:
    """Calendar dates written in a reply ('2026-12-02', 'Wed 2 Dec 2026', '2 December', 'Dec 2'). A date without a
    year is put in the year that brings it nearest to today, so '27 Nov' written on 1 Dec is in the past (find_dates
    instead reads a resident's '27 Nov' as the next one). Used by the reply guards that check past dates."""
    found = []
    for kind, pattern in _PATTERNS[:4]:
        for m in pattern.finditer(text):
            resolved = _resolve(kind, m, today)
            if resolved is None:
                continue
            if kind in ("day_month", "month_day") and not m.group(3):
                options = []
                for year in (today.year - 1, today.year, today.year + 1):
                    try:
                        options.append(date(year, resolved.month, resolved.day))
                    except ValueError:
                        continue
                resolved = min(options, key=lambda d: abs((d - today).days))
            found.append(resolved)
    return found


_TIME_AMPM = re.compile(r"\b(\d{1,2})(?::([0-5]\d))?\s*(a\.?m\.?|p\.?m\.?)(?![a-z])", re.I)
_TIME_RANGE = re.compile(r"\b(\d{1,2})\s*(?:-|to|till|until)\s*\d{1,2}\s*(a\.?m\.?|p\.?m\.?)(?![a-z])", re.I)
_TIME_24 = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
_TIME_WORDS = re.compile(r"\b(\d{1,2})\s+in\s+the\s+(morning|afternoon|evening|night)\b", re.I)


def _hhmm(hour: int, minute: int = 0) -> str:
    return f"{hour:02d}:{minute:02d}"


def find_times(text: str) -> list[str]:
    """Clock times written by the resident, as HH:MM, in order of appearance. '8 to 9 pm' gives the start, 20:00."""
    found = []
    taken: list[tuple[int, int]] = []

    def add(start, end, value):
        if all(end <= s or start >= e for s, e in taken):
            taken.append((start, end))
            found.append((start, value))

    for m in _TIME_RANGE.finditer(text):
        hour = int(m.group(1)) % 12 + (12 if m.group(2).lower().startswith("p") else 0)
        add(m.start(), m.end(), _hhmm(hour))
    for m in _TIME_AMPM.finditer(text):
        hour = int(m.group(1))
        if 1 <= hour <= 12:
            hour = hour % 12 + (12 if m.group(3).lower().startswith("p") else 0)
            add(m.start(), m.end(), _hhmm(hour, int(m.group(2) or 0)))
    for m in _TIME_WORDS.finditer(text):
        hour = int(m.group(1)) % 12
        if m.group(2).lower() in ("afternoon", "evening", "night"):
            hour += 12
        add(m.start(), m.end(), _hhmm(hour))
    for m in _TIME_24.finditer(text):
        add(m.start(), m.end(), _hhmm(int(m.group(1)), int(m.group(2))))
    return [v for _, v in sorted(found)]


def fmt_day(d: date | str) -> str:
    """'Sat 5 Dec 2026' (no platform-specific strftime flags, so it also works on Windows)."""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return f"{d:%a} {d.day} {d:%b %Y}"


def fmt_dt(dt: datetime | str) -> str:
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt)
    return f"{fmt_day(dt.date())}, {dt:%H:%M}"

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_WEEKDAYS = {
    "monday": 0, "mon": 0, "somwar": 0, "सोमवार": 0, "திங்கள்": 0,
    "tuesday": 1, "tue": 1, "mangalwar": 1, "मंगलवार": 1, "செவ்வாய்": 1,
    "wednesday": 2, "wed": 2, "budhwar": 2, "बुधवार": 2, "புதன்": 2,
    "thursday": 3, "thu": 3, "guruwar": 3, "गुरुवार": 3, "வியாழன்": 3,
    "friday": 4, "fri": 4, "shukrawar": 4, "शुक्रवार": 4, "வெள்ளி": 4,
    "saturday": 5, "sat": 5, "shaniwar": 5, "शनिवार": 5, "சனி": 5,
    "sunday": 6, "sun": 6, "raviwar": 6, "रविवार": 6, "ஞாயிறு": 6,
}

_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")


@dataclass
class DateResolution:
    date: Optional[dt.date] = None
    day_offset: Optional[int] = None
    error: Optional[str] = None  # "SUNDAY_NOT_ALLOWED" | "OUT_OF_WINDOW" | "UNPARSEABLE"
    suggested_date: Optional[dt.date] = None

    @property
    def ok(self) -> bool:
        return self.date is not None and self.error is None

    def iso(self) -> Optional[str]:
        return self.date.isoformat() if self.date else None


def today_ist() -> dt.date:
    return dt.datetime.now(IST).date()


def next_valid_ist_date(start: Optional[dt.date] = None, min_offset: int = 1) -> dt.date:
    base = start or today_ist()
    for offset in range(min_offset, 5):
        cand = base + dt.timedelta(days=offset)
        if cand.weekday() != 6:  # Never Sunday
            return cand
    return base + dt.timedelta(days=1)


def valid_ist_dates(base: Optional[dt.date] = None) -> list[dt.date]:
    anchor = base or today_ist()
    out: list[dt.date] = []
    for offset in range(0, 4):
        cand = anchor + dt.timedelta(days=offset)
        if cand.weekday() != 6:
            out.append(cand)
    return out


def validate_ist_date(candidate: dt.date, base: Optional[dt.date] = None) -> DateResolution:
    anchor = base or today_ist()
    offset = (candidate - anchor).days
    if candidate.weekday() == 6:
        nxt = next_valid_ist_date(anchor, min_offset=max(1, offset + 1))
        return DateResolution(
            date=None,
            day_offset=offset,
            error="SUNDAY_NOT_ALLOWED",
            suggested_date=nxt,
        )
    if offset < 0 or offset > 3:
        nxt = next_valid_ist_date(anchor, min_offset=1)
        return DateResolution(
            date=None,
            day_offset=offset,
            error="OUT_OF_WINDOW",
            suggested_date=nxt,
        )
    return DateResolution(date=candidate, day_offset=offset, error=None)


def resolve_ist_date(
    text: Optional[str] = None,
    day_offset: Optional[int] = None,
    base: Optional[dt.date] = None,
) -> DateResolution:
    anchor = base or today_ist()

    if day_offset is not None:
        return validate_ist_date(anchor + dt.timedelta(days=day_offset), anchor)

    if not text:
        return DateResolution(error="UNPARSEABLE", suggested_date=next_valid_ist_date(anchor, 1))

    low = text.strip().lower()

    m_iso = _ISO_DATE_RE.search(low)
    if m_iso:
        try:
            d = dt.date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
            return validate_ist_date(d, anchor)
        except ValueError:
            pass

    # +2 days: parso / day after tomorrow
    if any(k in low for k in ["day after tomorrow", "parso", "parson", "परसों", "நாளை மறுநாள்", "மறுநாள்"]):
        return validate_ist_date(anchor + dt.timedelta(days=2), anchor)

    # +3 days
    if any(k in low for k in ["3 days", "three days", "in 3 days", "तीन दिन", "3 நாள்"]):
        return validate_ist_date(anchor + dt.timedelta(days=3), anchor)

    # +1 day: tomorrow / kal / naalai
    if any(k in low for k in ["tomorrow", "kal", "tmrw", "tmw", "कल", "நாளை"]):
        return validate_ist_date(anchor + dt.timedelta(days=1), anchor)

    # 0 days: today / aaj / inru
    if any(k in low for k in ["today", "aaj", "आज", "இன்று"]):
        return validate_ist_date(anchor, anchor)

    # Weekday names
    for name, wd in _WEEKDAYS.items():
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", low) or name in low and not name.isascii():
            delta = (wd - anchor.weekday()) % 7
            return validate_ist_date(anchor + dt.timedelta(days=delta), anchor)

    # Numeric offset like "+2" or "in 2 days"
    m_off = re.search(r"(?:\+|in\s+)(\d)\s*(?:d|day|days)?", low)
    if m_off:
        return validate_ist_date(anchor + dt.timedelta(days=int(m_off.group(1))), anchor)

    return DateResolution(error="UNPARSEABLE", suggested_date=next_valid_ist_date(anchor, 1))

"""Helpers for working out when a post was published.

YouTube only shows relative times ("3 months ago"), but the data it sends
contains exact times in two places:

* In the feed, the "Report" menu item of each post carries a base64 protobuf
  blob (``showEngagementPanelEndpoint.globalConfiguration.params``) holding the
  publish time in Unix seconds. This is only present for logged-in requests.
* The post page (``/post/<id>``) has
  ``microformat.microformatDataRenderer.publishDate``, an ISO 8601 string with
  microseconds and a UTC offset. This is also available logged out.

Every value read from the feed is checked against the relative text before
being trusted, so a change in YouTube's undocumented format results in "no
timestamp" rather than a wrong one.
"""
import re
import time
from datetime import datetime, timedelta, timezone

from .protobuf import get_path
from .utils import safely_get_value_from_key as safe

# feed post -> actionMenu item -> params, then: field 117 -> field 3 (a base64
# string holding another message) -> 9 -> 6 -> 5 -> 1 = publish time, Unix seconds
REPORT_PARAMS_TIMESTAMP_PATH = ["b64", 117, 3, "b64", 9, 6, 5, 1]

RELATIVE_TIME_REGEX = re.compile(r"(?P<magnitude>[0-9]+) (?P<unit>second|minute|hour|day|week|month|year)s? ago")
ISO_DATETIME_REGEX = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})[T ](?P<time>\d{2}:\d{2}(?::\d{2})?)(?:\.(?P<fraction>\d+))?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?$"
)

UNIT_SECONDS = {
    "second": 1,
    "minute": 60,
    "hour": 60 * 60,
    "day": 60 * 60 * 24,
    "week": 60 * 60 * 24 * 7,
    "month": 60 * 60 * 24 * 30.44,
    "year": 60 * 60 * 24 * 365.25,
}

# the earliest plausible community post, used when the relative text can't be parsed
EARLIEST_POST_TIMESTAMP = 1262304000  # 2010-01-01T00:00:00Z


def relative_text_bounds(published_text, now=None):
    """Return (earliest, latest) Unix timestamps a relative text like
    "shared 3 months ago (edited)" can describe, with generous slack for
    YouTube's rounding. Returns None if the text can't be parsed."""
    if not published_text:
        return None
    match = RELATIVE_TIME_REGEX.search(published_text)
    if not match:
        return None
    if now is None:
        now = time.time()
    magnitude = int(match.group("magnitude"))
    unit = UNIT_SECONDS[match.group("unit")]
    youngest_age = magnitude * unit
    oldest_age = (magnitude + 1) * unit
    slack = 0.1 * oldest_age + 2 * UNIT_SECONDS["day"]
    return (now - oldest_age - slack, now - youngest_age + slack)


def is_plausible_timestamp(timestamp, published_text=None, now=None):
    """Check a candidate publish time against the relative text (if parseable)
    and against hard limits."""
    if not isinstance(timestamp, int) or isinstance(timestamp, bool):
        return False
    if now is None:
        now = time.time()
    if timestamp < EARLIEST_POST_TIMESTAMP or timestamp > now + UNIT_SECONDS["day"]:
        return False
    bounds = relative_text_bounds(published_text, now)
    if bounds is None:
        return True
    return bounds[0] <= timestamp <= bounds[1]


def timestamp_from_action_menu(action_menu, published_text=None, now=None):
    """Read the publish time out of a feed post's actionMenu, or None."""
    for item in safe(action_menu, "menuRenderer", "items", default=None) or []:
        params = safe(
            item, "menuServiceItemRenderer", "serviceEndpoint", "showEngagementPanelEndpoint", "globalConfiguration", "params"
        )
        if not isinstance(params, str):
            continue
        try:
            value = get_path(params, REPORT_PARAMS_TIMESTAMP_PATH)
        except Exception:
            value = None
        if isinstance(value, int) and is_plausible_timestamp(value, published_text, now):
            return value
    return None


def parse_iso_datetime(value):
    """Parse an ISO 8601 string (any number of fraction digits, optional
    offset) into an aware UTC datetime. Naive values are taken as UTC.
    Returns None if it can't be parsed. Works on Python 3.7+."""
    if not isinstance(value, str):
        return None
    match = ISO_DATETIME_REGEX.match(value.strip())
    if not match:
        return None
    clock = match.group("time")
    if clock.count(":") == 1:
        clock += ":00"
    fraction = (match.group("fraction") or "0")[:6].ljust(6, "0")
    try:
        parsed = datetime.strptime(f"{match.group('date')}T{clock}", "%Y-%m-%dT%H:%M:%S").replace(microsecond=int(fraction))
    except ValueError:
        return None
    tz = match.group("tz")
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        parsed = parsed.replace(tzinfo=timezone(sign * offset))
    else:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def to_utc_iso(value):
    """Format a Unix timestamp or datetime as an ISO 8601 UTC string, e.g.
    2026-10-26T03:15:05+00:00 (microseconds are kept when present)."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    else:
        moment = datetime.fromtimestamp(value, timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def utc_now_timestamp():
    """Current Unix time in whole seconds (Unix time is always UTC)."""
    return int(datetime.now(timezone.utc).timestamp())


def publish_date_from_post_page(data):
    """Read the ISO publish date from a post page's ytInitialData, or None."""
    for path in (
        ("microformat", "microformatDataRenderer", "publishDate"),
        ("microformat", "microformatDataRenderer", "postDetails", "discussionForumPosting", "datePublished"),
    ):
        value = safe(data, *path)
        if isinstance(value, str) and parse_iso_datetime(value):
            return value
    return None

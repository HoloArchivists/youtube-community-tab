import json
import re
import time
from hashlib import sha1

# Fallbacks, used until a page has been loaded and its ytcfg read
CLIENT_VERSION = "2.20230928.04.00"
API_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
YOUTUBE_ORIGIN = "https://www.youtube.com"

YTCFG_REGEX = re.compile(r"ytcfg\.set\s*\(\s*({.+?})\s*\)\s*;")

# Values from the most recently loaded page's ytcfg (client version, api key,
# login state, session ids). Shared by everything that uses requests_cache.
YTCFG = {}


def safely_get_value_from_key(*args, default=None):
    obj = args[0]
    keys = args[1:]

    for key in keys:
        try:
            obj = obj[key]
        except Exception:
            return default

    return obj


def safely_pop_value_from_key(*args):
    obj = args[0]
    keys = args[1:-1]

    for key in keys:
        try:
            obj = obj[key]
        except Exception:
            return None

    pop_key = args[-1]

    if pop_key in obj:
        obj.pop(pop_key)


def search_key(key, data, current_key=[]):
    found = []

    if type(data).__name__ == "dict":
        keys = list(data.keys())
    elif type(data).__name__ == "list":
        keys = list(range(len(data)))
    else:
        return []

    if key in keys:
        found.append((current_key + [key], data[key]))
        keys.remove(key)

    for k in keys:
        found += search_key(key, data[k], current_key=current_key + [k])

    return found


def save_object_to_file(obj, path):
    with open(path, "w") as f:
        f.write(json.dumps(obj, indent=4))


def get_auth_header(sapisid):
    timestring = str(int(time.time()))
    return f"SAPISIDHASH {timestring}_" + sha1(" ".join([timestring, sapisid, YOUTUBE_ORIGIN]).encode()).hexdigest()


def update_ytcfg(html):
    """Read every ytcfg.set({...}) block of a page into YTCFG. Values that
    describe the page's session (login state, session ids) are replaced, so a
    page without them clears stale ones. The login state is always cleared, so
    after a page without any ytcfg it reads as unknown rather than as the
    previous page's value. Returns the values found."""
    YTCFG.pop("LOGGED_IN", None)
    found = {}
    for match in YTCFG_REGEX.finditer(html or ""):
        try:
            value = json.loads(match.group(1))
        except ValueError:
            continue
        if isinstance(value, dict):
            found.update(value)
    if found:
        for key in ("LOGGED_IN", "DATASYNC_ID", "DELEGATED_SESSION_ID", "USER_SESSION_ID", "SESSION_INDEX"):
            YTCFG.pop(key, None)
        YTCFG.update(found)
    return found


def get_client_version():
    value = YTCFG.get("INNERTUBE_CLIENT_VERSION")
    return value if isinstance(value, str) and value else CLIENT_VERSION


def get_api_key():
    value = YTCFG.get("INNERTUBE_API_KEY")
    return value if isinstance(value, str) and value else API_KEY


def get_browse_endpoint():
    return f"{YOUTUBE_ORIGIN}/youtubei/v1/browse?key={get_api_key()}"


def is_logged_in():
    """True/False from the last loaded page's ytcfg, None if unknown."""
    value = YTCFG.get("LOGGED_IN")
    return value if isinstance(value, bool) else None


def get_cookie_value(cookie_jar, name, domain="youtube.com"):
    """Value of a cookie, preferring the one set for `domain` over cookies of
    the same name for other domains (e.g. .google.com)."""
    fallback = None
    for cookie in cookie_jar or []:
        if cookie.name != name:
            continue
        if cookie.domain.lstrip(".").endswith(domain):
            return cookie.value
        if fallback is None:
            fallback = cookie.value
    return fallback


def _parse_data_sync_id(data_sync_id):
    # "delegated_session_id||user_session_id" for brand accounts, "user_session_id||" otherwise
    if not isinstance(data_sync_id, str) or not data_sync_id:
        return None, None
    first, _, second = data_sync_id.partition("||")
    if second:
        return first, second
    return None, first


def _make_sid_authorization(scheme, sid, origin, user_session_id=None):
    timestamp = str(round(time.time()))
    hash_parts = []
    if user_session_id:
        hash_parts.append(user_session_id)
    hash_parts.extend([timestamp, sid, origin])
    sidhash = sha1(" ".join(hash_parts).encode()).hexdigest()
    parts = [timestamp, sidhash]
    if user_session_id:
        parts.append("u")
    return f"{scheme} {'_'.join(parts)}"


def get_auth_headers(cookie_jar, origin=YOUTUBE_ORIGIN):
    """Authorization headers for logged-in requests, built the same way as
    yt-dlp does. Returns {} when there are no auth cookies."""
    sapisid = get_cookie_value(cookie_jar, "SAPISID")
    sapisid_1p = get_cookie_value(cookie_jar, "__Secure-1PAPISID")
    sapisid_3p = get_cookie_value(cookie_jar, "__Secure-3PAPISID")
    # YouTube falls back to __Secure-3PAPISID when SAPISID is missing
    sapisid = sapisid or sapisid_3p

    headers = {}
    if not (sapisid or sapisid_1p or sapisid_3p):
        return headers

    delegated_session_id, user_session_id = _parse_data_sync_id(YTCFG.get("DATASYNC_ID"))
    delegated_session_id = YTCFG.get("DELEGATED_SESSION_ID") or delegated_session_id
    user_session_id = YTCFG.get("USER_SESSION_ID") or user_session_id

    authorizations = [
        _make_sid_authorization(scheme, sid, origin, user_session_id)
        for scheme, sid in (("SAPISIDHASH", sapisid), ("SAPISID1PHASH", sapisid_1p), ("SAPISID3PHASH", sapisid_3p))
        if sid
    ]
    headers["Authorization"] = " ".join(authorizations)
    headers["X-Origin"] = origin

    session_index = YTCFG.get("SESSION_INDEX")
    if delegated_session_id:
        headers["X-Goog-PageId"] = delegated_session_id
    if delegated_session_id or session_index is not None:
        headers["X-Goog-AuthUser"] = str(session_index if session_index is not None else 0)
    if YTCFG.get("LOGGED_IN") is True:
        headers["X-Youtube-Bootstrap-Logged-In"] = "true"
    return headers

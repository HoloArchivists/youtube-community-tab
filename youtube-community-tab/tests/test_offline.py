"""Offline tests: no network access. Run with `python -m pytest tests/test_offline.py`."""
import http.cookiejar
import json
import os
import re
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import fakes  # noqa: E402
from youtube_community_tab.community_tab import CommunityTab  # noqa: E402
from youtube_community_tab.cookies import NetscapeCookieJar, load_cookie_file, save_cookie_file, has_login_cookies  # noqa: E402
from youtube_community_tab.helpers import utils  # noqa: E402
from youtube_community_tab.helpers.protobuf import decode_message, get_path  # noqa: E402
from youtube_community_tab.helpers.timestamps import (  # noqa: E402
    is_plausible_timestamp, parse_iso_datetime, relative_text_bounds, timestamp_from_action_menu, to_utc_iso,
    publish_date_from_post_page
)
from youtube_community_tab.post import Post  # noqa: E402

DAY = 24 * 60 * 60
NOW = 1795777719  # 2026-11-27


# ---------------------------------------------------------------- protobuf

def test_decode_message_and_nested_path():
    blob = fakes.report_params("UgkxA", "UC1", 1792984505)
    assert get_path(blob, ["b64", 117, 3, "b64", 9, 6, 5, 1]) == 1792984505
    assert get_path(blob, ["b64", 117, 2]) == b"UgkxA"
    assert get_path(blob, ["b64", 999]) is None


@pytest.mark.parametrize("garbage", [b"\xff\xff\xff", b"\x08", b"\x0a\x05ab", "not base64 !!", None, 12])
def test_decode_garbage_returns_none(garbage):
    assert decode_message(garbage) is None or isinstance(decode_message(garbage), dict)
    assert get_path(garbage, ["b64", 117, 3, "b64", 9, 6, 5, 1]) is None


# ---------------------------------------------------------------- timestamps

def test_timestamp_from_action_menu():
    ts = NOW - 32 * DAY
    menu = fakes.action_menu(fakes.report_params("UgkxA", "UC1", ts))
    assert timestamp_from_action_menu(menu, "1 month ago", now=NOW) == ts
    assert timestamp_from_action_menu(menu, "1 month ago (edited)", now=NOW) == ts


def test_timestamp_rejected_when_it_disagrees_with_relative_text():
    menu = fakes.action_menu(fakes.report_params("UgkxA", "UC1", NOW - 5 * 365 * DAY))
    assert timestamp_from_action_menu(menu, "1 month ago", now=NOW) is None
    # in the future
    menu = fakes.action_menu(fakes.report_params("UgkxA", "UC1", NOW + 10 * DAY))
    assert timestamp_from_action_menu(menu, "unparseable text", now=NOW) is None


def test_timestamp_missing_or_broken_menu():
    assert timestamp_from_action_menu(None, "1 month ago") is None
    assert timestamp_from_action_menu({"menuRenderer": {"items": [{}]}}, "1 month ago") is None
    assert timestamp_from_action_menu(fakes.action_menu("@@garbage@@"), "1 month ago") is None


@pytest.mark.parametrize("text,age_days", [
    ("1 month ago", 32), ("10 months ago", 326), ("1 year ago", 693), ("3 years ago", 1452),
    ("shared 6 years ago", 2347), ("1 year ago (edited)", 427), ("2 weeks ago", 15), ("5 days ago", 5),
])
def test_relative_bounds_accept_real_examples(text, age_days):
    # pairs seen on a real channel: YouTube rounds down
    earliest, latest = relative_text_bounds(text, now=NOW)
    assert earliest <= NOW - age_days * DAY <= latest
    assert is_plausible_timestamp(NOW - age_days * DAY, text, now=NOW)


def test_parse_iso_datetime_variants():
    assert to_utc_iso(parse_iso_datetime("2026-10-25T20:15:05.201932-07:00")) == "2026-10-26T03:15:05.201932+00:00"
    # 5 fraction digits (Python < 3.11 fromisoformat can't parse this)
    assert parse_iso_datetime("2025-09-26T20:59:54.63878-07:00").microsecond == 638780
    assert to_utc_iso(parse_iso_datetime("2020-01-01T00:00:00Z")) == "2020-01-01T00:00:00+00:00"
    assert to_utc_iso(parse_iso_datetime("2020-01-01T10:00:00+1000")) == "2020-01-01T00:00:00+00:00"
    assert parse_iso_datetime("1 month ago") is None
    assert to_utc_iso(1792984505) == "2026-10-26T03:15:05+00:00"


def test_publish_date_from_post_page():
    data = {"microformat": {"microformatDataRenderer": {"publishDate": "2026-10-25T20:15:05.201932-07:00"}}}
    assert publish_date_from_post_page(data) == "2026-10-25T20:15:05.201932-07:00"
    assert publish_date_from_post_page({"microformat": {}}) is None


# ---------------------------------------------------------------- posts

def test_repost_of_deleted_post():
    post = Post.from_data(fakes.shared_post(timestamp=int(time.time()) - 6 * 365 * DAY - 30 * DAY))
    assert post.original_post is None
    assert post.is_shared
    assert post.original_post_unavailable == "This post is no longer available."
    assert post.published_timestamp is not None
    j = post.as_json()
    # the original keys first, in their original order, then the added ones
    assert list(j) == ["post_id", "channel_id", "author", "content_text", "backstage_attachment", "vote_count",
                       "sponsor_only_badge", "original_post", "comment_count", "like_count", "original_post_deleted_message"]
    assert j["original_post"] is None
    assert j["original_post_deleted_message"] == "This post is no longer available."
    # reposts call the author picture "thumbnail"; it is archived as authorThumbnail like on other posts
    assert j["author"]["authorThumbnail"] == {"thumbnails": [{"url": "//yt3.example/a.jpg"}]}


@pytest.mark.parametrize("label,liked,expected", [
    ("Like this post along with 5,961 other people", False, 5961),
    ("Like this post along with 1 other person", False, 1),
    # the label leaves out the viewer, so a post the viewer liked gets the same total as for anyone else
    ("Like this post along with 5,960 other people", True, 5961),
    ("Like this post", False, None),
])
def test_like_count(label, liked, expected):
    post = Post.from_data(fakes.backstage_post(buttons=fakes.action_buttons(likes_label=label, liked=liked)))
    assert post.as_json()["like_count"] == expected


def test_comment_count_and_no_viewer_state():
    post = Post.from_data(fakes.backstage_post(buttons=fakes.action_buttons(comments="1.2K")))
    j = post.as_json()
    assert j["comment_count"] == {"accessibility": {"accessibilityData": {"label": "1.2K comments"}}, "simpleText": "1.2K"}
    assert j["original_post_deleted_message"] is None
    text = json.dumps(j)
    for viewer_specific in ("isToggled", "voteStatus", "INDIFFERENT", "Unlike", "actionMenu"):
        assert viewer_specific not in text
    # a post without buttons (e.g. comments switched off) still has the keys
    j = Post.from_data(fakes.backstage_post()).as_json()
    assert j["comment_count"] is None and j["like_count"] is None


def test_tracking_tokens_and_playback_urls_are_stripped():
    video_link = {
        "text": "watch",
        "navigationEndpoint": {
            "clickTrackingParams": "tracking",
            "commandMetadata": {"webCommandMetadata": {"url": "/watch?v=abc"}},
            "watchEndpoint": {
                "videoId": "abc",
                "watchEndpointSupportedOnesieConfig": {"html5PlaybackOnesieConfig": {"commonConfig": {
                    "url": "https://rr1---sn-example.googlevideo.com/initplayback?ip=203.0.113.9&id=x"}}},
            },
        },
        "loggingDirectives": {"trackingParams": "tracking", "visibility": {"types": "12"}},
    }
    raw = fakes.backstage_post(attachment=fakes.image_attachment(), buttons=fakes.action_buttons())
    raw["backstagePostRenderer"]["contentText"]["runs"].append(video_link)
    raw["backstagePostRenderer"]["backstageAttachment"]["backstageImageRenderer"]["command"] = {"clickTrackingParams": "tracking", "x": 1}
    j = Post.from_data(raw).as_json()
    text = json.dumps(j)
    assert "tracking" not in text and "googlevideo" not in text and "203.0.113.9" not in text
    run = j["content_text"]["runs"][1]
    assert run["navigationEndpoint"]["watchEndpoint"] == {"videoId": "abc"}
    assert run["navigationEndpoint"]["commandMetadata"]["webCommandMetadata"]["url"] == "/watch?v=abc"
    assert run["loggingDirectives"] == {"visibility": {"types": "12"}}
    assert j["backstage_attachment"]["backstageImageRenderer"]["command"] == {"x": 1}


def test_repost_with_original():
    post = Post.from_data(fakes.shared_post(original=fakes.backstage_post()))
    assert post.original_post is not None and post.original_post.post_id == "UgkxTESTPOST0000000000000000000001"
    assert post.as_json()["original_post"]["post_id"] == post.original_post.post_id


def test_post_json_does_not_contain_new_attributes():
    post = Post.from_data(fakes.backstage_post(timestamp=int(time.time()) - 32 * DAY))
    assert post.published_timestamp is not None
    assert "published_timestamp" not in post.as_json() and "is_shared" not in post.as_json()


def test_collaboration_video_byline():
    channel_run = {"text": "Solo", "navigationEndpoint": {"browseEndpoint": {"browseId": "UC1"}}}
    collab_run = {"text": "A and B", "navigationEndpoint": {"showDialogCommand": {"title": "Collaborators"}}}
    attachment = {"videoRenderer": {
        "videoId": "abc",
        "longBylineText": {"runs": [dict(channel_run), dict(collab_run)]},
        "shortBylineText": {"runs": [dict(collab_run)]},
        "ownerText": {"runs": [dict(collab_run)]},
    }}
    post = Post.from_data(fakes.backstage_post(attachment=attachment))
    runs = post.backstage_attachment["videoRenderer"]["longBylineText"]["runs"]
    assert runs[0] == {"text": "Solo", "browseEndpoint": {"browseId": "UC1"}}  # cleaned exactly as before
    assert runs[1] == collab_run  # left as sent


def test_community_tab_ignore_errors():
    # Post.from_data modifies its input, so every CommunityTab gets fresh items
    def items():
        return [
            {"backstagePostThreadRenderer": {"post": fakes.backstage_post(post_id="UgkxGOOD1")}},
            {"backstagePostThreadRenderer": {"post": {"backstagePostRenderer": {"postId": "UgkxBROKEN"}}}},
            {"backstagePostThreadRenderer": {"post": fakes.backstage_post(post_id="UgkxGOOD2")}},
        ]
    strict = CommunityTab("UC1")
    with pytest.raises(KeyError):
        strict.append_posts_from_items(items())

    lenient = CommunityTab("UC1", ignore_errors=True)
    lenient.append_posts_from_items(items())
    assert [p.post_id for p in lenient.posts] == ["UgkxGOOD1", "UgkxGOOD2"]
    assert [pid for pid, _ in lenient.failed_posts] == ["UgkxBROKEN"]
    assert lenient.posts_continuation_token is False


# ---------------------------------------------------------------- ytcfg / auth

def test_ytcfg_and_client_version(monkeypatch):
    monkeypatch.setattr(utils, "YTCFG", {})
    assert utils.get_client_version() == utils.CLIENT_VERSION
    html = '<script>ytcfg.set({"INNERTUBE_CLIENT_VERSION":"2.20261125.00.00","LOGGED_IN":true,"DATASYNC_ID":"abc||"});</script>'
    utils.update_ytcfg(html)
    assert utils.get_client_version() == "2.20261125.00.00"
    assert utils.is_logged_in() is True
    utils.update_ytcfg('<script>ytcfg.set({"LOGGED_IN":false});</script>')
    assert utils.is_logged_in() is False and "DATASYNC_ID" not in utils.YTCFG
    # a page without ytcfg leaves the login state unknown, not the previous page's value
    utils.update_ytcfg('<script>ytcfg.set({"LOGGED_IN":true,"DATASYNC_ID":"abc||"});</script>')
    utils.update_ytcfg("<html>consent page</html>")
    assert utils.is_logged_in() is None and utils.YTCFG["DATASYNC_ID"] == "abc||"
    assert utils.get_client_version() == "2.20261125.00.00"


def _jar(*cookies):
    jar = http.cookiejar.CookieJar()
    for name, value, domain in cookies:
        jar.set_cookie(http.cookiejar.Cookie(0, name, value, None, False, domain, True, domain.startswith("."), "/", True,
                                             True, None, False, None, None, {}))
    return jar


def test_auth_headers(monkeypatch):
    monkeypatch.setattr(utils, "YTCFG", {"DATASYNC_ID": "user123||", "SESSION_INDEX": 0, "LOGGED_IN": True})
    assert utils.get_auth_headers(_jar()) == {}
    jar = _jar(("SAPISID", "google-value", ".google.com"), ("SAPISID", "yt-value", ".youtube.com"),
               ("__Secure-1PAPISID", "p1", ".youtube.com"), ("__Secure-3PAPISID", "p3", ".youtube.com"))
    headers = utils.get_auth_headers(jar)
    assert re.fullmatch(r"SAPISIDHASH \d+_[0-9a-f]{40}_u SAPISID1PHASH \d+_[0-9a-f]{40}_u SAPISID3PHASH \d+_[0-9a-f]{40}_u",
                        headers["Authorization"])
    assert headers["X-Goog-AuthUser"] == "0" and headers["X-Youtube-Bootstrap-Logged-In"] == "true"
    assert utils.get_cookie_value(jar, "SAPISID") == "yt-value"
    # SAPISID missing: falls back to __Secure-3PAPISID
    assert utils.get_auth_headers(_jar(("__Secure-3PAPISID", "p3", ".youtube.com")))["Authorization"].startswith("SAPISIDHASH ")


# ---------------------------------------------------------------- cookies

COOKIE_FILE = """# Netscape HTTP Cookie File
.youtube.com\tTRUE\t/\tTRUE\t1830330855\tSAPISID\tsapisid
#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1830330855\tLOGIN_INFO\tlogin
.youtube.com\tTRUE\t/\tTRUE\t0\tYSC\tsession
.youtube.com\tTRUE\t/\tTRUE\tnot-a-number\tBAD\tx
this line is broken
www.youtube.com\tTRUE\t/\tFALSE\t1830330855\tFLAGMISMATCH\ty
"""


def test_cookie_jar_lenient_load(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text(COOKIE_FILE, encoding="utf-8")
    warnings = []
    jar = load_cookie_file(str(path), warn=warnings.append)
    names = {c.name for c in jar}
    assert names == {"SAPISID", "LOGIN_INFO", "YSC", "FLAGMISMATCH"}
    assert len(warnings) == 2
    ysc = next(c for c in jar if c.name == "YSC")
    assert ysc.expires is None and ysc.discard  # session cookie kept
    assert has_login_cookies(jar)
    # the standard library rejects the whole file because of the broken lines
    with pytest.warns(UserWarning), pytest.raises(http.cookiejar.LoadError):
        http.cookiejar.MozillaCookieJar(str(path)).load()


def test_cookie_jar_json_rejected(tmp_path):
    path = tmp_path / "cookies.json"
    path.write_text('[{"name": "SID"}]', encoding="utf-8")
    with pytest.raises(http.cookiejar.LoadError, match="JSON"):
        load_cookie_file(str(path))


def test_cookie_save_roundtrip_with_backup(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text(COOKIE_FILE, encoding="utf-8")
    jar = load_cookie_file(str(path))
    jar.set_cookie(next(iter(_jar(("NEW", "1", ".youtube.com")))))
    backup = save_cookie_file(jar, str(path))
    assert backup == f"{path}.bak" and open(backup, encoding="utf-8").read() == COOKIE_FILE
    saved = path.read_text(encoding="utf-8")
    assert "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1830330855\tLOGIN_INFO\tlogin" in saved
    assert ".youtube.com\tTRUE\t/\tTRUE\t0\tYSC\tsession" in saved
    assert not os.path.exists(f"{path}.tmp")
    again = {c.name for c in load_cookie_file(str(path))}
    assert again == {"SAPISID", "LOGIN_INFO", "YSC", "FLAGMISMATCH", "NEW"}


def test_expired_cookies_are_dropped(tmp_path):
    path = tmp_path / "cookies.txt"
    path.write_text("# Netscape HTTP Cookie File\n"
                    ".youtube.com\tTRUE\t/\tTRUE\t1000000000\tOLD\texpired\n"
                    ".youtube.com\tTRUE\t/\tTRUE\t1830330855\tSAPISID\tfresh\n"
                    ".youtube.com\tTRUE\t/\tTRUE\t0\tYSC\tsession\n", encoding="utf-8")
    jar = load_cookie_file(str(path))
    assert {c.name for c in jar} == {"SAPISID", "YSC"}
    jar.set_cookie(next(iter(_jar(("STALE", "x", ".youtube.com")))))
    next(c for c in jar if c.name == "STALE").expires = 1000000000
    save_cookie_file(jar, str(path), backup=False)
    assert {c.name for c in load_cookie_file(str(path))} == {"SAPISID", "YSC"}


def test_save_converts_plain_jar(tmp_path):
    path = tmp_path / "out.txt"
    assert save_cookie_file(_jar(("A", "1", ".youtube.com")), str(path)) is None
    assert isinstance(load_cookie_file(str(path)), NetscapeCookieJar)

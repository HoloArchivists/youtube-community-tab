"""Offline tests for ytct.py (no network). Run from the repo root:
    python -m pytest tests
The youtube_community_tab package must be installed (pip install ./youtube-community-tab)
or importable; the source folder is added to sys.path below as a fallback.
"""
import json
import os
import subprocess
import sys
import time
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB_SRC = os.path.join(ROOT, "youtube-community-tab", "src")
LIB_TESTS = os.path.join(ROOT, "youtube-community-tab", "tests")
# ROOT goes first so this repo's ytct.py wins over any other copy on the path
for path in (LIB_TESTS, LIB_SRC, ROOT):
    if path in sys.path:
        sys.path.remove(path)
    sys.path.insert(0, path)

import fakes  # noqa: E402
import ytct  # noqa: E402
from youtube_community_tab.post import Post  # noqa: E402

DAY = 24 * 60 * 60


# ---------------------------------------------------------------- helpers

class FakeCommunityTab:
    """Stands in for CommunityTab: serves one page of prepared feed items."""
    feed = []

    def __init__(self, channel_name, ignore_errors=False):
        self.channel_name = channel_name
        self.ignore_errors = ignore_errors
        self.posts, self.failed_posts = [], []
        self.posts_continuation_token = None
        self.logged_in = None

    def load_posts(self, expire_after=0):
        for raw in FakeCommunityTab.feed():
            try:
                self.posts.append(Post.from_data(raw))
            except Exception as e:
                if not self.ignore_errors:
                    raise
                self.failed_posts.append((None, e))
        self.posts_continuation_token = False


class FakeResponse:
    def __init__(self, status=200, content_type="image/jpeg", body=b"\xff\xd8image"):
        self.status_code, self.body = status, body
        self.headers = {"Content-Type": content_type} if content_type else {}
        self.ok = status < 400

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def iter_content(self, size):
        yield self.body

    def raise_for_status(self):
        if not self.ok:
            raise ytct.requests.HTTPError(f"{self.status_code} error")


def recent(days):
    return int(time.time()) - days * DAY


def make_downloader(tmp_path, responses=None, **options):
    options.setdefault("directory", str(tmp_path / "out"))
    downloader = ytct.Downloader(log=None, **options)
    calls = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return (responses or {}).get(url, FakeResponse())
    downloader._file_session.get = fake_get
    downloader.requested = calls
    return downloader


@pytest.fixture
def feed(monkeypatch):
    monkeypatch.setattr(ytct, "CommunityTab", FakeCommunityTab)
    monkeypatch.setattr(Post, "fetch_published_date", staticmethod(lambda post_id, expire_after=0: None))

    def set_feed(builder):
        FakeCommunityTab.feed = staticmethod(builder)
    return set_feed


# ---------------------------------------------------------------- import / CLI

def test_import_has_no_side_effects(tmp_path):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([ROOT, LIB_SRC]))
    result = subprocess.run([sys.executable, "-c", "import ytct"], cwd=str(tmp_path), env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "" and os.listdir(str(tmp_path)) == []


def test_cli_defaults_match_options():
    namespace = ytct.get_arguments([])
    assert ytct.Options.from_namespace(namespace) == ytct.Options()
    namespace = ytct.get_arguments(["-i", "--no-save-cookies", "--dates", "-r", "--cookies-from-browser", "firefox:x", "UC1"])
    options = ytct.Options.from_namespace(namespace)
    assert options.ignore_errors and not options.save_cookies and options.dates and options.reverse
    assert options.cookies_from_browser == "firefox:x" and namespace.links == ["UC1"]


@pytest.mark.parametrize("link,expected", [
    ("https://www.youtube.com/post/UgwZnKDoI3bB0QFSTBV4AaABCQ", ("post", "UgwZnKDoI3bB0QFSTBV4AaABCQ")),
    ("UgwZnKDoI3bB0QFSTBV4AaABCQ", ("post", "UgwZnKDoI3bB0QFSTBV4AaABCQ")),
    ("https://www.youtube.com/channel/UC1uv2Oq6kNxgATlCiez59hw/community?lb=UgwZnKDoI3bB0QFSTBV4AaABCQ", ("post", "UgwZnKDoI3bB0QFSTBV4AaABCQ")),
    ("https://www.youtube.com/channel/UC1uv2Oq6kNxgATlCiez59hw/posts", ("channel", "UC1uv2Oq6kNxgATlCiez59hw")),
    ("https://youtube.com/@Some.Handle-1/posts?si=abc", ("handle", "@Some.Handle-1")),
    ("UC1uv2Oq6kNxgATlCiez59hw", ("channel", "UC1uv2Oq6kNxgATlCiez59hw")),
    ("@TokoyamiTowa", ("handle", "@TokoyamiTowa")),
])
def test_parse_link(link, expected):
    assert ytct.parse_link(link) == expected


def test_parse_link_invalid():
    with pytest.raises(ytct.InvalidLinkError):
        ytct.parse_link("https://example.com/whatever")


def test_handle_resolution(monkeypatch):
    page = types.SimpleNamespace(ok=True, text='..."externalId":"UC1uv2Oq6kNxgATlCiez59hw"...')
    monkeypatch.setattr(ytct.requests_cache, "get", lambda url, **kw: page)
    assert ytct.get_channel_id_from_handle("@x") == "UC1uv2Oq6kNxgATlCiez59hw"
    page.text = "no id here"
    with pytest.raises(ytct.ChannelNotFoundError, match="data format may have changed"):
        ytct.get_channel_id_from_handle("@x")


# ---------------------------------------------------------------- output

def test_json_output_matches_as_json(tmp_path, feed):
    feed(lambda: [fakes.backstage_post(post_id="UgkxA"), fakes.shared_post(post_id="UgwB")])
    with make_downloader(tmp_path) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    assert result.downloaded == ["UgkxA", "UgwB"] and result.ok
    for raw in (fakes.backstage_post(post_id="UgkxA"), fakes.shared_post(post_id="UgwB")):
        post = Post.from_data(raw)
        written = (tmp_path / "out" / f"{post.post_id}.json").read_bytes()
        assert written == json.dumps(post.as_json(), ensure_ascii=False).encode("utf8")


def test_dates_metadata(tmp_path, feed, monkeypatch):
    feed(lambda: [
        fakes.backstage_post(post_id="UgkxFEED", timestamp=recent(32)),
        fakes.backstage_post(post_id="UgkxPAGE"),
        fakes.shared_post(post_id="UgwSHARE"),
    ])
    fetched = []

    def fetch(post_id, expire_after=0):
        fetched.append(post_id)
        return "2026-10-25T20:15:05.201932-07:00"
    monkeypatch.setattr(Post, "fetch_published_date", staticmethod(fetch))
    with make_downloader(tmp_path, dates=True) as downloader:
        downloader.download_channel("UC0000000000000000000001")

    def published(post_id):
        return json.loads((tmp_path / "out" / f"{post_id}.json").read_text(encoding="utf8"))["_published"]
    feed_pub = published("UgkxFEED")
    assert list(feed_pub) == ["lastUpdatedTimestamp", "lastPublishedString", "publishedTimestamp", "publishedDate"]
    assert abs(feed_pub["lastUpdatedTimestamp"] - time.time()) < 60  # UTC, not shifted by the local offset
    assert feed_pub["lastPublishedString"] == "1 month ago"
    assert feed_pub["publishedDate"].endswith("+00:00")
    page_pub = published("UgkxPAGE")
    assert page_pub["publishedTimestamp"] == 1792984505 and page_pub["publishedDate"] == "2026-10-26T03:15:05.201932+00:00"
    # reposts' pages have no date, so nothing is fetched and the keys are left out
    assert list(published("UgwSHARE")) == ["lastUpdatedTimestamp", "lastPublishedString"]
    assert fetched == ["UgkxPAGE"]


def test_repost_original_written_with_published(tmp_path, feed):
    feed(lambda: [fakes.shared_post(post_id="UgwR", original=fakes.backstage_post(post_id="UgkxORIG", published="1 year ago", timestamp=recent(400)))])
    with make_downloader(tmp_path, dates=True) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    repost = json.loads((tmp_path / "out" / "UgwR.json").read_text(encoding="utf8"))
    assert "publishedTimestamp" in repost["original_post"]["_published"]
    assert (tmp_path / "out" / "UgkxORIG.json").exists()
    assert sorted(os.path.basename(f) for f in result.files) == ["UgkxORIG.json", "UgwR.json"]


# ---------------------------------------------------------------- errors and archive

def _feed_with_bad_image():
    return [
        fakes.backstage_post(post_id="UgkxOK1"),
        fakes.backstage_post(post_id="UgkxBAD", attachment=fakes.image_attachment("https://img.example/bad=s1")),
        fakes.backstage_post(post_id="UgkxOK2"),
    ]


BAD_IMAGE = {"https://img.example/bad=s0?imgmax=0": FakeResponse(500, "text/html")}


def test_failure_stops_without_ignore_errors(tmp_path, feed):
    feed(_feed_with_bad_image)
    archive = tmp_path / "archive.txt"
    with make_downloader(tmp_path, BAD_IMAGE, post_archive=str(archive)) as downloader:
        with pytest.raises(ytct.requests.HTTPError):
            downloader.download_channel("UC0000000000000000000001")
    assert archive.read_text().split() == ["UgkxOK1"]


def test_ignore_errors_skips_and_does_not_archive(tmp_path, feed):
    feed(_feed_with_bad_image)
    archive = tmp_path / "logs" / "archive.txt"
    with make_downloader(tmp_path, BAD_IMAGE, post_archive=str(archive), ignore_errors=True) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    assert result.downloaded == ["UgkxOK1", "UgkxOK2"]
    assert [f.item for f in result.failed] == ["UgkxBAD"]
    assert archive.read_text().split() == ["UgkxOK1", "UgkxOK2"]
    # second run: archived posts are skipped, the failed one is retried
    with make_downloader(tmp_path, post_archive=str(archive)) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    assert result.skipped == ["UgkxOK1", "UgkxOK2"] and result.downloaded == ["UgkxBAD"]


def test_unparseable_feed_post_with_ignore_errors(tmp_path, feed):
    feed(lambda: [fakes.backstage_post(post_id="UgkxOK1"), {"backstagePostRenderer": {"postId": "UgkxBROKEN"}}])
    with make_downloader(tmp_path, ignore_errors=True) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    assert result.downloaded == ["UgkxOK1"] and len(result.failed) == 1


def test_json_write_failure_is_not_archived_and_not_fatal(tmp_path, feed, monkeypatch):
    feed(lambda: [fakes.backstage_post(post_id="UgkxA"), fakes.backstage_post(post_id="UgkxB")])
    real_dumps = ytct.json.dumps

    def dumps(obj, **kwargs):
        if obj.get("post_id") == "UgkxA":
            raise OSError("disk full")
        return real_dumps(obj, **kwargs)
    monkeypatch.setattr(ytct.json, "dumps", dumps)
    archive = tmp_path / "archive.txt"
    with make_downloader(tmp_path, post_archive=str(archive)) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    assert result.downloaded == ["UgkxB"] and isinstance(result.failed[0].error, ytct.PostWriteError)
    assert archive.read_text().split() == ["UgkxB"]


def test_reverse_and_skip_download(tmp_path, feed):
    feed(lambda: [fakes.backstage_post(post_id="UgkxNEW"), fakes.backstage_post(post_id="UgkxOLD")])
    archive = tmp_path / "archive.txt"
    with make_downloader(tmp_path, post_archive=str(archive), reverse=True, skip_download=True) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    assert archive.read_text().split() == ["UgkxOLD", "UgkxNEW"]
    assert result.downloaded == [] and not (tmp_path / "out" / "UgkxNEW.json").exists()


def test_unavailable_single_post(tmp_path, monkeypatch):
    def unavailable(post_id, expire_after=0):
        raise ytct.PostNotAvailableError(f"YouTube can't show post {post_id}: Something went wrong")
    monkeypatch.setattr(Post, "from_post_id", staticmethod(unavailable))
    with make_downloader(tmp_path) as downloader:
        with pytest.raises(ytct.PostUnavailableError):
            downloader.download_post("UgwX")
    with make_downloader(tmp_path, ignore_errors=True) as downloader:
        assert [f.item for f in downloader.download_all(["UgwX", "nonsense"]).failed] == ["UgwX", "nonsense"]


def test_output_directory_failure(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(ytct.SetupError):
        ytct.Downloader(directory=str(blocker / "sub"), log=None)


def test_main_exit_codes(tmp_path, feed, capsys):
    feed(_feed_with_bad_image)
    out = str(tmp_path / "out")
    os.makedirs(os.path.join(out))
    # pre-create the bad image so nothing is requested from the network
    open(os.path.join(out, "UgkxBAD.jpg"), "wb").close()
    assert ytct.main(["-d", out, "https://www.youtube.com/channel/UC0000000000000000000001/posts"]) == 0
    assert capsys.readouterr().out.rstrip().endswith("[ytct] finished")
    # an unparseable link is a failure, with or without -i
    assert ytct.main(["-d", out, "https://example.com/nope"]) == 1
    assert ytct.main(["-d", out, "-i", "https://example.com/nope"]) == 1


class PagedCommunityTab(FakeCommunityTab):
    """Serves the feed as page 1, then fails on page 2."""

    def load_posts(self, expire_after=0):
        if self.posts_continuation_token is None:
            super().load_posts(expire_after)
            self.posts_continuation_token = "page2"
        else:
            raise KeyError("onResponseReceivedEndpoints")


def test_later_page_failure_keeps_loaded_posts_with_ignore_errors(tmp_path, feed, monkeypatch):
    monkeypatch.setattr(ytct, "CommunityTab", PagedCommunityTab)
    feed(lambda: [fakes.backstage_post(post_id="UgkxP1"), fakes.backstage_post(post_id="UgkxP2")])
    archive = tmp_path / "archive.txt"
    with make_downloader(tmp_path, post_archive=str(archive), ignore_errors=True) as downloader:
        result = downloader.download_channel("UC0000000000000000000001")
    assert result.downloaded == ["UgkxP1", "UgkxP2"]
    assert [f.item for f in result.failed] == ["UC0000000000000000000001 (posts page 2)"]
    assert archive.read_text().split() == ["UgkxP1", "UgkxP2"]
    # without -i the page failure still stops the run
    with make_downloader(tmp_path) as downloader:
        with pytest.raises(KeyError):
            downloader.download_channel("UC0000000000000000000001")


def test_channel_without_posts_tab_is_channel_not_found():
    from youtube_community_tab.community_tab import CommunityTab as LibraryCommunityTab
    with pytest.raises(ytct._LibraryChannelNotFoundError, match="posts tab"):
        LibraryCommunityTab.get_community_tab([{"tabRenderer": {"endpoint": {"commandMetadata": {"webCommandMetadata": {"url": "/@x/videos"}}}}}])


def test_post_page_without_initial_data_is_unavailable(monkeypatch):
    page = types.SimpleNamespace(status_code=429, text="<html>rate limited</html>")
    monkeypatch.setattr(ytct.requests_cache, "get", lambda url, **kw: page)
    with pytest.raises(ytct.PostNotAvailableError, match="HTTP 429"):
        Post.from_post_id("UgwX")


# ---------------------------------------------------------------- images

def test_placeholder_thumbnail_404_is_saved(tmp_path):
    attachment = {"videoRenderer": {"thumbnail": {"thumbnails": [{"url": "https://i.ytimg.com/img/no_thumbnail.jpg"}]}}}
    responses = {"https://i.ytimg.com/img/maxresdefault.jpg": FakeResponse(404, "image/jpeg")}
    with make_downloader(tmp_path, responses) as downloader:
        files = downloader.download_attachments("post:x", attachment, str(tmp_path / "out" / "UgkxV"))
    assert [os.path.basename(f) for f in files] == ["UgkxV_thumb.jpg"]


def test_existing_image_is_not_requested_again(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "UgkxI.png").write_bytes(b"png")
    with make_downloader(tmp_path) as downloader:
        files = downloader.download_attachments("post:x", fakes.image_attachment(), str(tmp_path / "out" / "UgkxI"))
    assert downloader.requested == [] and files[0].endswith("UgkxI.png")


def test_image_extension_from_content_type(tmp_path):
    with make_downloader(tmp_path, {"https://yt3.example/image=s0?imgmax=0": FakeResponse(200, "image/webp")}) as downloader:
        files = downloader.download_attachments("post:x", fakes.image_attachment(), str(tmp_path / "out" / "UgkxW"))
    assert files[0].endswith("UgkxW.webp") and open(files[0], "rb").read() == b"\xff\xd8image"


# ---------------------------------------------------------------- browser cookies (optional yt-dlp)

def test_browser_cookies_without_ytdlp(monkeypatch):
    monkeypatch.setitem(sys.modules, "yt_dlp", None)
    monkeypatch.setitem(sys.modules, "yt_dlp.cookies", None)
    with pytest.raises(ytct.CookieError, match="needs yt-dlp"):
        ytct.load_browser_cookies("firefox", log=None)


def _fake_ytdlp(monkeypatch, extract):
    package = types.ModuleType("yt_dlp")
    module = types.ModuleType("yt_dlp.cookies")
    if extract is not None:
        module.extract_cookies_from_browser = extract
    package.cookies = module
    monkeypatch.setitem(sys.modules, "yt_dlp", package)
    monkeypatch.setitem(sys.modules, "yt_dlp.cookies", module)


def test_browser_cookies_with_fake_ytdlp(monkeypatch):
    from test_offline import _jar
    seen = {}

    def extract(browser, profile=None, logger=None):
        seen.update(browser=browser, profile=profile)
        logger.warning("just a warning")
        return _jar(("LOGIN_INFO", "x", ".youtube.com"), ("SAPISID", "y", ".youtube.com"), ("OTHER", "z", ".example.com"))
    _fake_ytdlp(monkeypatch, extract)
    jar = ytct.load_browser_cookies("Firefox:default-release", log=None)
    assert seen == {"browser": "firefox", "profile": "default-release"}
    assert sorted(c.name for c in jar) == ["LOGIN_INFO", "SAPISID"]


@pytest.mark.parametrize("extract,match", [
    (None, "no extract_cookies_from_browser"),
    (lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database locked")), "database locked"),
    (lambda *a, **k: [], "no YouTube cookies"),
])
def test_browser_cookie_failures(monkeypatch, extract, match):
    _fake_ytdlp(monkeypatch, extract)
    with pytest.raises(ytct.CookieError, match=match):
        ytct.load_browser_cookies("chrome", log=None)


def test_browser_cookie_failure_falls_back_to_cookie_file(tmp_path, monkeypatch):
    _fake_ytdlp(monkeypatch, None)
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t1830330855\tSAPISID\tv\n", encoding="utf-8")
    messages = []
    with ytct.Downloader(directory=str(tmp_path), cookies=str(cookie_file), cookies_from_browser="chrome",
                         log=lambda c, m, end="\n": messages.append(m)):
        pass
    assert any("no extract_cookies_from_browser" in m for m in messages)
    assert any(m == f"loaded cookies from {cookie_file}" for m in messages)


LOGIN_COOKIE_FILE = ("# Netscape HTTP Cookie File\n"
                     ".youtube.com\tTRUE\t/\tTRUE\t1830330855\tSAPISID\tmember-sapisid\n"
                     ".youtube.com\tTRUE\t/\tTRUE\t1830330855\tLOGIN_INFO\tmember-login\n")


def test_close_saves_own_cookies_after_another_downloader(tmp_path):
    cookie_file = tmp_path / "member.txt"
    cookie_file.write_text(LOGIN_COOKIE_FILE, encoding="utf-8")
    first = ytct.Downloader(directory=str(tmp_path), cookies=str(cookie_file), log=None)
    second = ytct.Downloader(directory=str(tmp_path), log=None)  # replaces the shared session's cookies
    first.close()
    second.close()
    saved = cookie_file.read_text(encoding="utf-8")
    assert "member-sapisid" in saved and "member-login" in saved and "SOCS" not in saved


def test_close_does_not_save_when_login_cookies_were_removed(tmp_path):
    cookie_file = tmp_path / "member.txt"
    cookie_file.write_text(LOGIN_COOKIE_FILE, encoding="utf-8")
    messages = []
    downloader = ytct.Downloader(directory=str(tmp_path), cookies=str(cookie_file),
                                 log=lambda c, m, end="\n": messages.append(m))
    ytct.requests_cache.cookies.clear(".youtube.com", "/", "LOGIN_INFO")  # as a Set-Cookie that expires it would
    downloader.close()
    assert cookie_file.read_text(encoding="utf-8") == LOGIN_COOKIE_FILE
    assert not (tmp_path / "member.txt.bak").exists()
    assert any("YouTube removed the login cookies" in m for m in messages)


# ---------------------------------------------------------------- legacy functions

def test_legacy_functions_still_work(tmp_path, monkeypatch):
    monkeypatch.setattr(ytct, "args", ytct.get_arguments(["-d", str(tmp_path), "--dates"]))
    post = Post.from_data(fakes.backstage_post(post_id="UgkxL", published="3 days ago", timestamp=recent(3)))
    assert set(ytct.get_timestamp_metadata(post)) >= {"lastUpdatedTimestamp", "lastPublishedString", "publishedTimestamp"}
    ytct.handle_post(post)
    assert "_published" in json.loads((tmp_path / "UgkxL.json").read_text(encoding="utf8"))
    assert ytct.get_time_diff_from_text("3 days ago")[0] == 3 * DAY
    assert ytct.clean_name("a/b") == "a_b"

#!/usr/bin/env python3
"""ytct: save YouTube channel posts (formerly the "community" tab) as .json
files, along with attached images and video thumbnails.

Command line:
    python ytct.py [options] CHANNEL_OR_POST_LINK [...]

From another Python script (put this folder on sys.path, or keep your script
next to ytct.py):
    import ytct

    with ytct.Downloader(directory="./posts", dates=True, ignore_errors=True) as downloader:
        result = downloader.download("https://www.youtube.com/@TokoyamiTowa/posts")
    print(result.downloaded, result.failed)

    # or, for a one-off call
    result = ytct.download(["https://www.youtube.com/post/Ugkx..."], directory="./posts")

Nothing happens on import. Cookies, folders and the archive file are only
touched when a Downloader is created. Note that the youtube_community_tab
library uses one HTTP session per process, so all Downloaders in a process
share the cookies of the most recently created one.
"""
import argparse
import dataclasses
import json
import os
import re
import sys
import urllib.parse as urlparse
from dataclasses import dataclass, field
from http import cookiejar
from typing import Callable, Iterable, List, Optional

import requests
from requests.cookies import RequestsCookieJar

from youtube_community_tab.requests_handler import requests_cache
from youtube_community_tab.post import Post, PostNotAvailableError
from youtube_community_tab.community_tab import CommunityTab
from youtube_community_tab.community_tab import ChannelNotFoundError as _LibraryChannelNotFoundError
from youtube_community_tab.cookies import NetscapeCookieJar, load_cookie_file, save_cookie_file, has_login_cookies
from youtube_community_tab.helpers.utils import is_logged_in
from youtube_community_tab.helpers.timestamps import parse_iso_datetime, to_utc_iso, utc_now_timestamp

POST_REGEX = r"^(?:(?:https?:\/\/)?(?:.*?\.)?(?:youtube\.com\/)((?:channel\/UC[a-zA-Z0-9_-]+\/community\?lb=)|post\/))?(?P<post_id>Ug[a-zA-Z0-9_-]+)(.*)?$"
CHANNEL_REGEX = r"^(?:(?:https?:\/\/)?(?:.*?\.)?(?:youtube\.com\/))((?P<channel_handle>@[\w.%-]+)|((channel\/)?(?P<channel_id>UC[a-zA-Z0-9_-]+)))(?:[\/?#].*)?$"
# tried in order when converting a handle to a channel id
CANONICAL_CHANNEL_REGEX = r"<link rel=\"canonical\" href=\"https?:\/\/(?:www\.)?youtube\.com\/channel\/(?P<channel_id>UC[a-zA-Z0-9_-]+)\""
EXTERNAL_ID_REGEX = r"\"externalId\":\"(?P<channel_id>UC[a-zA-Z0-9_-]+)\""
HANDLE_TO_ID_REGEX = r"\"header\":\{\"c4TabbedHeaderRenderer\":\{\"channelId\":\"(?P<channel_id>UC[a-zA-Z0-9_-]+)\""
POST_DATE_REGEX = r"(?P<magnitude>[0-9]{1,2}) (?P<unit>(second|minute|hour|day|week|month|year))s? ago(?P<edited> \(edited\))?$"
CLEAN_FILENAME_KINDA = r"[^\w\-_\. \[\]\(\)]"
BLOCK_SIZE = 1024
TIME_FACTORS = {
    "second": 1,
    "minute": 60,
    "hour": 60 * 60,
    "day": 60 * 60 * 24,
    "week": 60 * 60 * 24 * 7,  # beyond 28 days it becomes 1 month ago
    "year": 60 * 60 * 24 * 365
}
# extensions checked to skip re-downloading an image that is already saved
IMAGE_EXTENSIONS = ("jpg", "png", "webp", "gif", "jpeg", "avif", "heic", "bmp")
# cookies kept from --cookies-from-browser, everything else in the browser is ignored
BROWSER_COOKIE_DOMAINS = ("youtube.com", "google.com")
DOWNLOAD_TIMEOUT = 60

# set by main(); used by the legacy module-level functions
args = None


# --------------------------------------------------------------------------- errors

class YtctError(Exception):
    """Base class for errors raised by ytct."""


class InvalidLinkError(YtctError, ValueError):
    """A link or id that is neither a post nor a channel."""


class ChannelNotFoundError(YtctError):
    """A channel (or handle) could not be loaded."""


class CookieError(YtctError):
    """Cookies could not be loaded."""


class SetupError(YtctError):
    """The output directory could not be created."""


class PostWriteError(YtctError):
    """A post's .json file could not be written."""


class PostUnavailableError(YtctError):
    """YouTube shows an error page instead of the post."""


# --------------------------------------------------------------------------- options and results

@dataclass
class Options:
    """Same settings as the command line flags, with the same defaults."""
    directory: str = field(default_factory=os.getcwd)
    cookies: Optional[str] = None
    post_archive: Optional[str] = None
    dates: bool = False
    reverse: bool = False
    skip_download: bool = False
    ignore_errors: bool = False
    save_cookies: bool = True
    cookies_from_browser: Optional[str] = None

    @classmethod
    def from_namespace(cls, namespace):
        """Build Options from an argparse namespace (unknown attributes are ignored)."""
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**{name: getattr(namespace, name) for name in names if hasattr(namespace, name)})


@dataclass
class Failure:
    item: str  # post id, or the link when a whole channel failed
    error: BaseException

    @property
    def message(self):
        return f"{type(self.error).__name__}: {self.error}"

    def __str__(self):
        return f"{self.item}: {self.message}"


@dataclass
class Result:
    downloaded: List[str] = field(default_factory=list)  # post ids written
    skipped: List[str] = field(default_factory=list)  # in the archive already, or --skip-download
    failed: List[Failure] = field(default_factory=list)
    files: List[str] = field(default_factory=list)  # every file written (json, images, thumbnails)

    @property
    def ok(self):
        return not self.failed

    def extend(self, other):
        self.downloaded.extend(other.downloaded)
        self.skipped.extend(other.skipped)
        self.failed.extend(other.failed)
        self.files.extend(other.files)
        return self


# --------------------------------------------------------------------------- logging

def print_log(component, message, end="\n"):
    print(f"[{component}] {message}", end=end)


def _no_log(component, message, end="\n"):
    pass


# --------------------------------------------------------------------------- cookies

def use_default_cookies():
    requests_cache.cookies.set(
        'SOCS',
        'CAESNQgDEitib3FfaWRlbnRpdHlmcm9udGVuZHVpc2VydmVyXzIwMjIwNzA1LjE2X3AwGgJwdCACGgYIgOedlgY',
        domain='.youtube.com',
        path='/'
    )
    requests_cache.cookies.set(
        'CONSENT',
        'PENDING+917',
        domain='.youtube.com',
        path='/'
    )


def use_cookies(cookie_jar_path, log=print_log):
    """Load a Netscape cookies file into the session. Falls back to the default
    (logged out) cookies if it can't be loaded. Returns the jar, or None."""
    log = log or _no_log
    try:
        cookie_jar = load_cookie_file(cookie_jar_path, warn=lambda message: log("ytct", message))
        log("ytct", f"loaded cookies from {cookie_jar_path}")
    except FileNotFoundError:
        use_default_cookies()
        log("ytct", f"could not find cookies file {cookie_jar_path}, continuing without cookies...")
        return None
    except (cookiejar.LoadError, OSError) as e:
        use_default_cookies()
        log("ytct", f"{e}")
        log("ytct", f"failed to load cookies from {cookie_jar_path}, continuing without cookies")
        return None
    requests_cache.cookies = cookie_jar
    return cookie_jar


class _YtdlpLogger:
    """The logger interface yt-dlp's cookie extraction expects."""

    def __init__(self, log):
        self.log = log

    def debug(self, message, *args, **kwargs):
        pass

    def info(self, message, *args, **kwargs):
        pass

    def warning(self, message, *args, **kwargs):
        self.log("cookies", f"yt-dlp: {message}")

    def error(self, message, *args, **kwargs):
        self.log("cookies", f"yt-dlp: {message}")


def _is_cookie_domain(domain, wanted):
    domain = (domain or "").lstrip(".").lower()
    return any(domain == d or domain.endswith("." + d) for d in wanted)


def load_browser_cookies(browser_spec, log=print_log):
    """Read YouTube/Google cookies straight from a browser using yt-dlp, if it
    is installed. `browser_spec` is BROWSER or BROWSER:PROFILE. Raises
    CookieError on any problem; yt-dlp is never required otherwise."""
    log = log or _no_log
    browser, _, profile = (browser_spec or "").partition(":")
    browser = browser.strip().lower()
    profile = profile.strip() or None
    if not browser:
        raise CookieError("no browser given for --cookies-from-browser")
    try:
        import yt_dlp.cookies as ytdlp_cookies
    except Exception as e:
        raise CookieError(f"--cookies-from-browser needs yt-dlp to be installed (pip install yt-dlp): {e}")
    extract = getattr(ytdlp_cookies, "extract_cookies_from_browser", None)
    if not callable(extract):
        raise CookieError("the installed yt-dlp version has no extract_cookies_from_browser, try updating it")
    try:
        try:
            source = extract(browser, profile, logger=_YtdlpLogger(log))
        except TypeError:
            # older/newer signature without the logger keyword
            source = extract(browser, profile)
    except Exception as e:
        raise CookieError(f"could not read cookies from {browser_spec}: {type(e).__name__}: {e}")

    jar = NetscapeCookieJar()
    try:
        for cookie in source:
            if _is_cookie_domain(cookie.domain, BROWSER_COOKIE_DOMAINS):
                jar.set_cookie(cookie)
    except Exception as e:
        raise CookieError(f"could not read cookies from {browser_spec}: {type(e).__name__}: {e}")
    if not len(jar):
        raise CookieError(f"no YouTube cookies found in {browser_spec}")
    return jar


# --------------------------------------------------------------------------- channels

def get_channel_id_from_handle(channel_handle):
    """Convert "@handle" to a channel id. Raises ChannelNotFoundError."""
    handle_url = f"https://youtube.com/{channel_handle}"
    channel_home_r = requests_cache.get(handle_url)
    if not channel_home_r.ok:
        raise ChannelNotFoundError(f"failed to convert channel handle to channel id, no response from {handle_url}")
    channel_home = channel_home_r.text
    for regex in (CANONICAL_CHANNEL_REGEX, EXTERNAL_ID_REGEX, HANDLE_TO_ID_REGEX):
        channel_id_m = re.search(regex, channel_home)
        if channel_id_m:
            return channel_id_m.group("channel_id")
    raise ChannelNotFoundError("failed to convert channel handle to channel id, data format may have changed")


def parse_link(link):
    """Return ("post", post_id), ("channel", channel_id) or ("handle", "@handle").
    Raises InvalidLinkError."""
    post_id_m = re.search(POST_REGEX, link)
    if post_id_m:
        return "post", post_id_m.group("post_id")
    channel_id_m = re.search(CHANNEL_REGEX, link)
    if channel_id_m:
        if channel_id_m.group("channel_handle"):
            return "handle", channel_id_m.group("channel_handle")
        return "channel", channel_id_m.group("channel_id")
    # bare ids, without a youtube.com link
    if re.fullmatch(r"UC[a-zA-Z0-9_-]{22}", link):
        return "channel", link
    if re.fullmatch(r"@[\w.%-]+", link):
        return "handle", link
    raise InvalidLinkError(f"could not parse link/id {link}")


# --------------------------------------------------------------------------- downloader

class Downloader:
    """Downloads posts with the given Options (or keyword arguments of the
    same names). Use as a context manager, or call close() when done, so
    updated cookies are written back to the --cookies file.

    `log` is called as log(component, message, end="\\n"); pass None to silence
    output. With configure_session=False the shared HTTP session's cookies are
    left exactly as they are.
    """

    def __init__(self, options: Optional[Options] = None, log: Optional[Callable] = print_log,
                 configure_session: bool = True, prepare: bool = True, **kwargs):
        options = options or Options()
        if kwargs:
            options = dataclasses.replace(options, **kwargs)
        self.options = options
        self.log = log or _no_log
        self.archive_path = None
        self._archive_ids = set()
        self._cookie_file = None
        self._cookie_jar = None  # the jar loaded from _cookie_file, the one written back on close()
        self._login_expected = False
        self._login_warned = False
        self._closed = False
        self._file_session = requests.Session()

        if configure_session:
            self._setup_cookies()
        if prepare:
            self._setup_archive()
            self._setup_directory()
        elif options.post_archive:
            self.archive_path = options.post_archive
            self._load_archive()

    # ---- context manager

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def close(self):
        """Save updated cookies back to the --cookies file (once)."""
        if self._closed:
            return
        self._closed = True
        self._file_session.close()
        if not (self._cookie_file and self.options.save_cookies):
            return
        # this Downloader's own jar: the shared session may hold another Downloader's cookies by now
        jar = self._cookie_jar
        if self._login_expected and not has_login_cookies(jar):
            # writing now would replace the file (and on the next run its backup) with logged-out cookies
            self.log("ytct", f"not saving cookies to {self._cookie_file}: YouTube removed the login cookies "
                             "during the run, the file is left as it was")
            return
        try:
            save_cookie_file(jar, self._cookie_file, backup=True)
        except Exception as e:
            self.log("ytct", f"failed to save cookies to {self._cookie_file}: {e}")

    # ---- setup

    def _setup_cookies(self):
        options = self.options
        if options.cookies_from_browser:
            try:
                jar = load_browser_cookies(options.cookies_from_browser, self.log)
                requests_cache.cookies = jar
                self._login_expected = has_login_cookies(jar)
                self.log("ytct", f"loaded cookies from {options.cookies_from_browser}")
                return
            except CookieError as e:
                self.log("ytct", str(e))
                fallback = f"cookies file {options.cookies}" if options.cookies else "no cookies"
                self.log("ytct", f"continuing with {fallback}")
        # start from a clean jar so cookies of an earlier Downloader don't leak in
        requests_cache.cookies = RequestsCookieJar()
        if options.cookies:
            jar = use_cookies(options.cookies, self.log)
            if jar is not None:
                self._cookie_file = options.cookies
                self._cookie_jar = jar
                self._login_expected = has_login_cookies(jar)
        else:
            use_default_cookies()

    def _setup_archive(self):
        post_archive = self.options.post_archive
        if not post_archive:
            return
        # making sure the directory of the log exists, create if necessary
        log_path = os.path.dirname(post_archive)
        if log_path and not os.path.isdir(log_path):
            try:
                os.makedirs(log_path)
            except Exception:
                self.log("ytct", "failed to create log directory")
        try:
            with open(post_archive, "a"):
                pass
            self.archive_path = post_archive
        except Exception:
            self.log("ytct", f"cannot write to the archive file {post_archive}, continuing...")
            return
        self._load_archive()

    def _load_archive(self):
        try:
            with open(self.archive_path, "r", encoding="utf8") as archive_file:
                self._archive_ids = set(archive_file.read().splitlines())
        except FileNotFoundError:
            self._archive_ids = set()

    def _setup_directory(self):
        if not os.path.isdir(self.options.directory):
            try:
                os.makedirs(self.options.directory)
            except Exception as e:
                self.log("ytct", "failed to create output directory")
                raise SetupError(f"failed to create output directory {self.options.directory}") from e

    # ---- archive

    def is_archived(self, post_id):
        return self.archive_path is not None and post_id in self._archive_ids

    def _record_archive(self, post_id):
        if not self.archive_path:
            return
        with open(self.archive_path, "a", encoding="utf8") as archive_file:
            archive_file.write(f"{post_id}\n")
        self._archive_ids.add(post_id)

    # ---- login checks

    def _warn_login(self, reason):
        if self._login_warned:
            return
        self._login_warned = True
        self.log("cookies", f"WARNING: {reason}. The cookies have likely expired or been rotated by the browser "
                            "they were exported from. Members-only posts will be missing. "
                            "See the readme section on keeping cookies valid.")

    def _check_login(self, logged_in=None):
        if not self._login_expected:
            return
        if logged_in is False:
            self._warn_login("YouTube did not accept the login cookies (not logged in)")
        elif not has_login_cookies(requests_cache.cookies):
            self._warn_login("YouTube removed the login cookies during the run")

    # ---- downloading

    def download_all(self, links: Iterable[str]) -> Result:
        """What the command line does: download every link, logging and
        skipping links that can't be parsed."""
        result = Result()
        for link in links:
            try:
                result.extend(self.download(link))
            except InvalidLinkError as e:
                self.log("ytct", f"could not parse link/id {link}")
                result.failed.append(Failure(link, e))
            except YtctError as e:
                if not self.options.ignore_errors:
                    raise
                self.log("ytct", str(e))
                result.failed.append(Failure(link, e))
            except Exception as e:
                if not self.options.ignore_errors:
                    raise
                self.log("ytct", f"failed to download {link}: {type(e).__name__}: {e}")
                result.failed.append(Failure(link, e))
        return result

    def download(self, link: str) -> Result:
        """Download a post or channel link/id. Raises InvalidLinkError."""
        kind, value = parse_link(link)
        if kind == "post":
            return self.download_post(value)
        return self.download_channel(value)

    def download_post(self, post_id: str) -> Result:
        result = Result()
        if self.is_archived(post_id):
            self.log(f"post:{post_id}", "already recorded in archive")
            result.skipped.append(post_id)
            return result
        try:
            try:
                post = Post.from_post_id(post_id)
            except PostNotAvailableError as e:
                raise PostUnavailableError(str(e)) from e
        except Exception as e:
            if not self.options.ignore_errors:
                raise
            self._post_failed(result, post_id, e)
            return result
        self._check_login(is_logged_in())
        if self.options.skip_download:
            result.skipped.append(post_id)
            self._record_archive(post_id)
            return result
        if self._process_post(post, result):
            self._record_archive(post_id)
        return result

    def download_channel(self, channel: str) -> Result:
        """`channel` is a channel id (UC...), a handle (@name) or a channel link."""
        channel_id = self.resolve_channel(channel)
        result = Result()
        ct = CommunityTab(channel_id, ignore_errors=self.options.ignore_errors)
        page_count = 1
        self.log("community tab", f"getting posts from community tab (page {page_count})", "\r")
        try:
            ct.load_posts(0)
        except _LibraryChannelNotFoundError as e:
            raise ChannelNotFoundError(str(e)) from e
        self._check_login(ct.logged_in)
        page_error = None
        while ct.posts_continuation_token:
            page_count += 1
            self.log("community tab", f"getting posts from community tab (page {page_count})", "\r")
            try:
                ct.load_posts(0)
            except Exception as e:
                if not self.options.ignore_errors:
                    raise
                # keep the posts of the pages already loaded; the rest are retried on the next run
                page_error = e
                break
            self._check_login()
        self.log("community tab", f"getting posts from community tab (page {page_count})")
        if page_error is not None:
            self.log("community tab", f"failed to get page {page_count}: {type(page_error).__name__}: {page_error}")
            self.log("community tab", "continuing with the posts of the earlier pages")
            result.failed.append(Failure(f"{channel_id} (posts page {page_count})", page_error))
        self.log("community tab", f"found {len(ct.posts)} posts")
        for post_id, error in ct.failed_posts:
            self._post_failed(result, post_id or "unknown post", error)

        posts = list(reversed(ct.posts)) if self.options.reverse else ct.posts
        for post in posts:
            if self.is_archived(post.post_id):
                self.log(f"post:{post.post_id}", "already recorded in archive")
                result.skipped.append(post.post_id)
                continue
            if not self.options.skip_download:
                if not self._process_post(post, result):
                    continue
            else:
                result.skipped.append(post.post_id)
            self._record_archive(post.post_id)
        return result

    def resolve_channel(self, channel: str) -> str:
        """Channel id for a channel id, handle or channel link."""
        if re.fullmatch(r"UC[a-zA-Z0-9_-]+", channel):
            return channel
        if channel.startswith("@"):
            return get_channel_id_from_handle(channel)
        kind, value = parse_link(channel)
        if kind == "channel":
            return value
        if kind == "handle":
            return get_channel_id_from_handle(value)
        raise InvalidLinkError(f"{channel} is a post, not a channel")

    def _process_post(self, post, result):
        """Save one post. Returns True on success. Failures are recorded in
        `result`; they are raised only when not ignoring errors (a failed
        .json write never stops the run, as before)."""
        try:
            files = self.save_post(post)
        except Exception as e:
            if not (self.options.ignore_errors or isinstance(e, PostWriteError)):
                raise
            self._post_failed(result, post.post_id, e)
            return False
        result.downloaded.append(post.post_id)
        result.files.extend(files)
        return True

    def _post_failed(self, result, post_id, error):
        component = f"post:{post_id}"
        self.log(component, f"failed: {type(error).__name__}: {error}")
        if self.archive_path:
            self.log(component, "not recorded in archive, it will be retried on the next run")
        result.failed.append(Failure(post_id, error))

    # ---- saving a post

    def save_post(self, post) -> List[str]:
        """Write a post's .json and attachments. Returns the written files.
        Raises PostWriteError (after downloading attachments) if the .json
        could not be written, and other exceptions for anything else."""
        files = []
        post_j = post.as_json()
        component = f"post:{post.post_id}"
        if post.original_post is not None:
            if self.options.dates:
                post_j["original_post"]["_published"] = self.get_timestamp_metadata(post.original_post)
            files.extend(self.save_post(post.original_post))
        elif post.original_post_unavailable:
            self.log(component, f"original post is not available ({post.original_post_unavailable})")
        post_file_name = f"{post.post_id}"
        post_file_dir = os.path.join(self.options.directory)
        post_file_path = os.path.join(post_file_dir, post_file_name)
        if self.options.dates:
            post_j["_published"] = self.get_timestamp_metadata(post)
        write_error = None
        try:
            if not os.path.isdir(post_file_dir):
                os.makedirs(post_file_dir)
            if os.path.isfile(f"{post_file_path}.json.tmp"):
                os.remove(f"{post_file_path}.json.tmp")
            self.log(component, f"writing {post_file_name}.json")
            with open(f"{post_file_path}.json.tmp", "w", encoding='utf8') as post_file:
                post_file.write(json.dumps(post_j, ensure_ascii=False))
            if os.path.isfile(f"{post_file_path}.json"):
                os.remove(f"{post_file_path}.json")
            os.rename(f"{post_file_path}.json.tmp", f"{post_file_path}.json")
            files.append(f"{post_file_path}.json")
        except Exception as e:
            self.log(component, f"failed to write file {post_file_path}")
            self.log(component, str(e))
            write_error = e
        if post.backstage_attachment:
            files.extend(self.download_attachments(component, post.backstage_attachment, post_file_path))
        if write_error is not None:
            raise PostWriteError(f"failed to write file {post_file_path}: {write_error}") from write_error
        return files

    def get_timestamp_metadata(self, post):
        timestamp_obj = {}
        # last updated time (Unix time is always UTC)
        timestamp_obj["lastUpdatedTimestamp"] = utc_now_timestamp()
        # string as it appears on YouTube
        timestamp_obj["lastPublishedString"] = post.get_published_string()
        # exact publish time, only when YouTube provides one
        published_timestamp, published_date = self.get_exact_publish_time(post)
        if published_timestamp is not None:
            timestamp_obj["publishedTimestamp"] = published_timestamp
        if published_date is not None:
            timestamp_obj["publishedDate"] = published_date
        return timestamp_obj

    def get_exact_publish_time(self, post, fetch_if_missing=True):
        """(Unix seconds, ISO 8601 UTC string) of when the post was published,
        or (None, None). Uses the feed's value when present; otherwise loads
        the post page once (not for reposts, whose pages don't have it)."""
        if (fetch_if_missing and post.published_timestamp is None and post.published_date is None
                and not post.is_shared and not getattr(post, "_ytct_publish_date_fetched", False)):
            post._ytct_publish_date_fetched = True
            try:
                post.published_date = Post.fetch_published_date(post.post_id)
            except Exception as e:
                self.log(f"post:{post.post_id}", f"could not get the exact publish date: {e}")
        parsed = parse_iso_datetime(post.published_date) if post.published_date else None
        if parsed is not None:
            return int(parsed.timestamp()), to_utc_iso(parsed)
        if post.published_timestamp is not None:
            return post.published_timestamp, to_utc_iso(post.published_timestamp)
        return None, None

    # ---- attachments

    def download_attachments(self, component, attachment, path) -> List[str]:
        files = []
        if "postMultiImageRenderer" in attachment:
            num_images = len(attachment["postMultiImageRenderer"]["images"])
            self.log(component, f"downloading {num_images} attached images")
            for image_i in range(0, num_images):
                files.extend(self.download_attachments(component, attachment["postMultiImageRenderer"]["images"][image_i], f"{path}_{image_i}"))
        elif "backstageImageRenderer" in attachment:
            self.log(component, "downloading image")
            image_url = attachment["backstageImageRenderer"]["image"]["thumbnails"][-1]["url"].split("=", 1)[0] + "=s0?imgmax=0"
            image_path = self._download_image(image_url, path, component, "image already downloaded, skipping")
            files.append(image_path)
        elif "videoRenderer" in attachment:
            thumb_url = None
            if "videoId" in attachment["videoRenderer"]:
                video_id = attachment["videoRenderer"]["videoId"]
                thumb_url = f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"
            elif "thumbnail" in attachment["videoRenderer"]:
                thumb_url = urlparse.urljoin(attachment["videoRenderer"]["thumbnail"]["thumbnails"][-1]["url"], "maxresdefault.jpg")
                self.log(component, "could not get video ID, video may be private or deleted")
            if thumb_url:
                self.log(component, "downloading thumbnail")
                thumb_path = self._download_image(thumb_url, f"{path}_thumb", component, "thumbnail already downloaded, skipping")
                files.append(thumb_path)
            else:
                self.log(component, "could not get video thumbnail url for post")
        return files

    def _download_image(self, url, base_path, component, already_downloaded_message):
        """Save `url` to `<base_path>.<ext>`, the extension coming from the
        Content-Type. Skips the request when the file already exists."""
        for ext in IMAGE_EXTENSIONS:
            if os.path.isfile(f"{base_path}.{ext}"):
                self.log(component, already_downloaded_message)
                return f"{base_path}.{ext}"
        with self._file_session.get(url, stream=True, allow_redirects=True, timeout=DOWNLOAD_TIMEOUT) as image_r:
            content_type = image_r.headers.get("Content-Type", "")
            # i.ytimg.com answers missing thumbnails (private/deleted videos) with a 404 that still
            # carries a placeholder image, which has always been saved; only non-image errors fail
            if not image_r.ok and not content_type.lower().startswith("image/"):
                image_r.raise_for_status()
            if "/" not in content_type:
                raise ValueError(f"no usable Content-Type ({content_type!r}) for {url}")
            image_ext = content_type.split("/", 1)[1].split(";", 1)[0].strip().replace("jpeg", "jpg")
            image_path = f"{base_path}.{image_ext}"
            if os.path.isfile(image_path):
                self.log(component, already_downloaded_message)
                return image_path
            if os.path.isfile(f"{image_path}.tmp"):
                os.remove(f"{image_path}.tmp")
            with open(f"{image_path}.tmp", "wb") as image_file:
                for chunk in image_r.iter_content(BLOCK_SIZE):
                    image_file.write(chunk)
        os.replace(f"{image_path}.tmp", image_path)
        return image_path


def download(links, log=print_log, **options) -> Result:
    """Download post/channel links in one call, e.g.
    download(["https://www.youtube.com/@name/posts"], directory="out", dates=True)."""
    if isinstance(links, str):
        links = [links]
    with Downloader(Options(**options), log=log) as downloader:
        return downloader.download_all(links)


# --------------------------------------------------------------------------- legacy functions
# Kept so scripts that used the old module-level functions keep working. They
# use the global `args` (set by main()) for options, like before.

def _legacy_downloader(post_archive=None):
    options = Options.from_namespace(args) if args is not None else Options()
    options = dataclasses.replace(options, post_archive=post_archive)
    return Downloader(options, configure_session=False, prepare=False)


def get_post(post_id, post_archive):
    return _legacy_downloader(post_archive).download_post(post_id)


def get_channel_posts(channel_id, post_archive):
    return _legacy_downloader(post_archive).download_channel(channel_id)


def handle_post(post):
    try:
        return _legacy_downloader().save_post(post)
    except PostWriteError:
        # previously only logged
        return []


def get_timestamp_metadata(post):
    return _legacy_downloader().get_timestamp_metadata(post)


def handle_post_timestamp(post, path):
    timestamp_obj = get_timestamp_metadata(post)
    # code removed for the time being to prevent trashing files of inexperienced users
    # the closest UTC timestamp, and the seconds difference from the furthest UTC timestamp
    # diff_to_nearest_possible_date, timestamp_obj["timestampAccuracy"], timestamp_obj["is_edited"] = get_time_diff_from_text(timestamp_obj["lastPublishedString"])
    # if diff_to_nearest_possible_date and timestamp_obj["timestampAccuracy"]:
    #     timestamp_obj["closestTimestamp"] = timestamp_obj["lastUpdatedTimestamp"] - diff_to_nearest_possible_date
    #     if os.path.isfile(f"{path}.json"):
    #         try:
    #             with open(f"{path}.json", "r") as previous_post_file:
    #                 previous_post_j = json.load(previous_post_file)
    #             if "_published" in previous_post_j:
    #                 previous_timestamp_obj = previous_post_j["_published"]
    #                 diff_since_last_update = timestamp_obj["lastUpdatedTimestamp"] - previous_timestamp_obj["lastUpdatedTimestamp"]
    #                 if previous_timestamp_obj["lastPublishedString"] == timestamp_obj["lastPublishedString"]:
    #                     # update accuracy based on time between current and last update
    #                     timestamp_obj["timestampAccuracy"] = previous_timestamp_obj["timestampAccuracy"] - diff_since_last_update
    #                 elif diff_since_last_update < previous_timestamp_obj["timestampAccuracy"]:
    #                     # time between change in update is less than previous accuracy, should be safe to change
    #                     # i.e. if you save a post 3 days after publish, accuracy is 72-96 hours
    #                     # if you then update 364 days after publish, and update again 1 year after publish
    #                     # the diff since last update is 24 hours, which is better than before
    #                     timestamp_obj["timestampAccuracy"] = diff_since_last_update
    #                 else:
    #                     # keep previous accuracy
    #                     timestamp_obj["timestampAccuracy"] = previous_timestamp_obj["timestampAccuracy"]
    #                 if previous_timestamp_obj["closestTimestamp"] < timestamp_obj["closestTimestamp"]:
    #                     # if closest timestamp is not better than previous, keep previous
    #                     timestamp_obj["closestTimestamp"] = previous_timestamp_obj["closestTimestamp"]
    #         except Exception as e:
    #             print_log("community post", f"failed to open previously downloaded post {post.post_id}")
    #             print_log("community post", str(e))


def get_time_diff_from_text(published_text):
    post_date_m = re.search(POST_DATE_REGEX, published_text)
    if post_date_m:
        mag = int(post_date_m.group("magnitude"))
        unit = post_date_m.group("unit")
        delta_secs = 0
        accuracy = 0
        if unit == "month":
            # absolute madness beyond this point
            delta_secs += TIME_FACTORS["day"] * 28
            if mag != 1:
                delta_secs += (mag - 1) * TIME_FACTORS["day"] * 30.4
            accuracy = TIME_FACTORS["day"] * 31 - 1
        else:
            delta_secs = mag * TIME_FACTORS[unit]
            accuracy = TIME_FACTORS[unit] - 1
        edited = False
        if post_date_m.group("edited"):
            edited = True
        return (delta_secs, accuracy, edited)
    else:
        print_log("community post:date", f"could not parse '{published_text}', open an issue?")
        return (None, None, None)


def handle_post_attachments(component, attachment, path):
    return _legacy_downloader().download_attachments(component, attachment, path)


def clean_name(text):
    return re.sub(CLEAN_FILENAME_KINDA, "_", text)


# --------------------------------------------------------------------------- command line

def build_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cookies", metavar="COOKIES FILE", type=str, help="path to a Netscape format cookies file where cookies will be read from/written to")
    parser.add_argument("-d", "--directory", type=str, help="save directory (defaults to current)", default=os.getcwd())
    parser.add_argument("--post-archive", metavar="FILE", type=str, help="download only posts not listed in the archive file and record the IDs of newly downloaded posts")
    parser.add_argument("--dates", action="store_true", help="write information about the post publish date")
    parser.add_argument("-r", "--reverse", action="store_true", help="download posts from oldest to newest")
    parser.add_argument("links", metavar="CHANNEL", nargs="*", help="youtube channel or community post link/id")
    parser.add_argument("--skip-download", action="store_true", help="skip downloading posts, intended for writing log")
    parser.add_argument("-i", "--ignore-errors", action="store_true",
                        help="skip posts that fail, list them at the end (exit code 1) and leave them out of the archive so the next run retries them")
    parser.add_argument("--no-save-cookies", dest="save_cookies", action="store_false",
                        help="do not write updated cookies back to the --cookies file")
    parser.add_argument("--cookies-from-browser", metavar="BROWSER[:PROFILE]", type=str,
                        help="read cookies from a browser (firefox, chrome, edge, brave, ...); needs yt-dlp installed")
    return parser


def get_arguments(argv=None):
    return build_parser().parse_args(argv)


def main(argv=None):
    """Command line entry point. Returns the exit code."""
    global args
    args = get_arguments(argv)
    try:
        with Downloader(Options.from_namespace(args)) as downloader:
            result = downloader.download_all(args.links)
    except SetupError:
        return 1
    except YtctError as e:
        print_log("ytct", str(e))
        return 1
    if result.failed:
        print_log("ytct", f"{len(result.failed)} failed:")
        for failure in result.failed:
            print_log("ytct", f"  {failure}")
    print_log("ytct", "finished")
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())

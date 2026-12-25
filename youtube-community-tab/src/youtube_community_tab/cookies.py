"""Netscape (cookies.txt) cookie jar that is more forgiving than the standard
library one, modelled on yt-dlp's YoutubeDLCookieJar.

Differences from http.cookiejar.MozillaCookieJar:

* cookies with an expiry of 0 are kept as session cookies instead of being
  dropped as expired (browser extensions export session cookies that way)
* a malformed line is skipped with a warning instead of failing the whole file
* a missing "# Netscape HTTP Cookie File" header line is tolerated
* JSON exported cookies get a clear error message
* "#HttpOnly_" lines are understood on every Python version and kept on save
* saving is atomic and can keep a backup of the previous file
"""
import io
import os
import re
import shutil
import time
from http import cookiejar

HTTPONLY_PREFIX = "#HttpOnly_"
HTTPONLY_ATTR = "HttpOnly"
NETSCAPE_MAGIC = "# Netscape HTTP Cookie File"
ENTRY_FIELDS = 7
EXPIRES_REGEX = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")

FILE_HEADER = """# Netscape HTTP Cookie File
# https://curl.haxx.se/rfc/cookie_spec.html
# This file was written by ytct. Edit with care.

"""


class NetscapeCookieJar(cookiejar.MozillaCookieJar):
    def __init__(self, filename=None, delayloadf=False, policy=None, warn=None):
        super().__init__(filename, delayloadf, policy)
        # callable(str) used for warnings about skipped lines
        self.warn = warn
        self.skipped_lines = []

    # expired cookies are dropped on load and save so they don't pile up in the file;
    # session cookies (no expiry) are always kept
    def load(self, filename=None, ignore_discard=True, ignore_expires=False):
        if filename is None:
            if self.filename is None:
                raise ValueError(cookiejar.MISSING_FILENAME_TEXT)
            filename = self.filename

        with open(filename, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()

        stripped = text.lstrip("﻿ \t\r\n")
        if stripped[:1] in ("[", "{"):
            raise cookiejar.LoadError(
                f"{filename} looks like a JSON cookie export, it must be in Netscape (cookies.txt) format"
            )

        cleaned = io.StringIO()
        cleaned.write(NETSCAPE_MAGIC + "\n")
        httponly = set()
        self.skipped_lines = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            line = line.lstrip("﻿")
            is_httponly = line.startswith(HTTPONLY_PREFIX)
            if is_httponly:
                line = line[len(HTTPONLY_PREFIX):]
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.split("\t")
            problem = None
            if len(fields) != ENTRY_FIELDS:
                problem = f"expected {ENTRY_FIELDS} tab separated fields, got {len(fields)}"
            elif fields[4] and not EXPIRES_REGEX.match(fields[4]):
                problem = f"invalid expiry {fields[4]!r}"
            if problem:
                self.skipped_lines.append(line_number)
                if self.warn:
                    self.warn(f"skipping line {line_number} of {filename}: {problem}")
                continue
            # the standard library rejects the whole file when this flag disagrees with the domain
            fields[1] = "TRUE" if fields[0].startswith(".") else "FALSE"
            if fields[4] == "0":
                # session cookie, MozillaCookieJar only understands an empty expiry
                fields[4] = ""
            if is_httponly:
                httponly.add((fields[0], fields[2], fields[5]))
            cleaned.write("\t".join(fields) + "\n")

        cleaned.seek(0)
        self._really_load(cleaned, filename, ignore_discard, ignore_expires)

        for cookie in self:
            if (cookie.domain, cookie.path, cookie.name) in httponly:
                cookie._rest[HTTPONLY_ATTR] = ""

    def save(self, filename=None, ignore_discard=True, ignore_expires=False):
        if filename is None:
            if self.filename is None:
                raise ValueError(cookiejar.MISSING_FILENAME_TEXT)
            filename = self.filename

        with open(filename, "w", encoding="utf-8", newline="\n") as f:
            f.write(FILE_HEADER)
            now = time.time()
            for cookie in self:
                if not ignore_discard and cookie.discard:
                    continue
                if not ignore_expires and cookie.is_expired(now):
                    continue
                name, value = cookie.name, cookie.value
                if value is None:
                    # a cookie without a value is written with an empty name, like curl does
                    name, value = "", name
                domain = cookie.domain
                if cookie.has_nonstandard_attr(HTTPONLY_ATTR):
                    domain = HTTPONLY_PREFIX + domain
                f.write("\t".join([
                    domain,
                    "TRUE" if cookie.domain.startswith(".") else "FALSE",
                    cookie.path,
                    "TRUE" if cookie.secure else "FALSE",
                    str(int(cookie.expires)) if cookie.expires is not None else "0",
                    name,
                    value,
                ]) + "\n")


def load_cookie_file(path, warn=None):
    """Load a cookies.txt file. Raises FileNotFoundError, cookiejar.LoadError or OSError."""
    jar = NetscapeCookieJar(path, warn=warn)
    jar.load()
    return jar


def save_cookie_file(jar, path, backup=True):
    """Write `jar` to `path` atomically. With backup=True the current file is
    copied to `<path>.bak` first. Returns the backup path or None."""
    if not isinstance(jar, NetscapeCookieJar):
        converted = NetscapeCookieJar()
        for cookie in jar:
            converted.set_cookie(cookie)
        jar = converted

    temp_path = f"{path}.tmp"
    jar.save(temp_path)

    backup_path = None
    if backup and os.path.isfile(path):
        backup_path = f"{path}.bak"
        shutil.copy2(path, backup_path)
    os.replace(temp_path, path)
    return backup_path


def has_login_cookies(jar):
    """True when the jar holds the cookies that make up a YouTube login
    (yt-dlp's check: LOGIN_INFO plus one of the SAPISID variants)."""
    names = {cookie.name for cookie in jar or [] if cookie.domain.lstrip(".").endswith("youtube.com")}
    return "LOGIN_INFO" in names and bool(names & {"SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"})

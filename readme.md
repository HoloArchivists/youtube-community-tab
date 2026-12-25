# YouTube Community Tab

This repo includes a fork of [bot-jonas/youtube-community-tab](https://github.com/bot-jonas/youtube-community-tab), as well as a script to scrape and dump community tab posts as .json files, along with all attached images and thumbnails.

## Setup / Update

Since this version of the youtube-community-tab package is slightly modified, you will need to install/update it from this repo to guarantee compatibility.
```sh
cd youtube-community-tab
pip install .
```

`ytct.py` and the package are updated together, so reinstall the package whenever you update `ytct.py`.

## Example Usage

```sh
python ytct.py --cookies cookies-youtube-com.txt -d "./Ninomae Ina_nis Ch. hololive-EN" https://www.youtube.com/channel/UCMwGHR0BTZuLsmjY_NT5Pwg/community
OR
./ytct.py --cookies cookies-youtube-com.txt -d "./Ninomae Ina_nis Ch. hololive-EN" https://www.youtube.com/@NinomaeInanis/community
```

Links can be channel links (`/channel/UC…`, `/@handle`), post links (`/post/Ug…`), or bare ids (`UC…`, `@handle`, `Ug…`).

## Arguments

```
-h, --help                    show this help message and exit
--cookies COOKIES FILE        a Netscape format cookies file, allows the script to
                              retrieve Membership-only posts. Cookies YouTube
                              updates during the run are written back to it
                              (the previous file is kept as COOKIES FILE.bak)
--no-save-cookies             don't write updated cookies back to the --cookies file
--cookies-from-browser BROWSER[:PROFILE]
                              read cookies straight from a browser (firefox, chrome,
                              edge, brave, ...). Needs yt-dlp to be installed; falls
                              back to --cookies (or no cookies) if it can't be used
-d, --directory DIRECTORY     save directory (defaults to current)
--post-archive FILE           download only posts not listed in the archive file
                              and record the IDs of newly downloaded posts
--dates                       write information about the post publish date
-r, --reverse                 set download order from oldest to newest post.
--skip-download               skip downloading posts, intended for writing the archive
-i, --ignore-errors           keep going when a post fails: failed posts are listed
                              at the end, left out of the archive so the next run
                              retries them, and the exit code is 1
```

The exit code is 0 when everything was downloaded and 1 when anything failed.

## Saved fields

Each post's .json holds `post_id`, `channel_id`, `author`, `content_text`, `backstage_attachment`, `vote_count`,
`sponsor_only_badge` and `original_post` (the reposted post, or `null`), followed by:

| Field | Example | Notes |
|---|---|---|
| `comment_count` | `{"accessibility": {"accessibilityData": {"label": "35 comments"}}, "simpleText": "35"}` | same shape as `vote_count`; `null` when YouTube shows no comment button (e.g. reposts) |
| `like_count` | `5961` | exact number of likes (`vote_count` is rounded, e.g. "5.9K"); `null` if not shown |
| `original_post_deleted_message` | `"This post is no longer available."` | only on reposts whose original was deleted, otherwise `null` |

For reposts, `author.authorThumbnail` holds the reposting channel's picture.

Nothing that depends on who downloaded the post is saved: your own like/dislike and vote status, the report menu,
YouTube's per-request tracking tokens (`trackingParams`, `clickTrackingParams`) and the video playback URLs in post
text (they contain the downloader's IP address) are all left out. For a post you liked yourself, `like_count`
still shows the same total everyone else sees.

## Publish dates (`--dates`)

With `--dates`, each post's .json gets a `_published` object:

```json
"_published": {
  "lastUpdatedTimestamp": 1795777719,
  "lastPublishedString": "1 month ago",
  "publishedTimestamp": 1792984505,
  "publishedDate": "2026-10-26T03:15:05.201932+00:00"
}
```

- `lastUpdatedTimestamp`: when the post was saved, as a Unix timestamp (UTC).
- `lastPublishedString`: the relative time as YouTube shows it.
- `publishedTimestamp` / `publishedDate`: the exact time the post was first published (edits don't change it),
  as a Unix timestamp and as an ISO 8601 UTC string. They are only written when YouTube provides the time:
  - with valid login cookies it comes with the channel's post list at no extra cost
    (`publishedDate` then has whole seconds);
  - otherwise each post's page is loaded once to get it (one extra request per post, with microseconds);
  - a repost's own page has no date, so a logged-out repost gets neither key.

## Keeping cookies valid

Google rotates the login cookies of a browser session while that browser stays open. Once that happens,
an exported copy of the cookies stops working, usually within hours or days. ytct prints a warning when
YouTube no longer accepts the cookies (members-only posts will then be missing).

To keep exported cookies working longer (the same advice yt-dlp gives):

1. Open a private/incognito window and log in to YouTube there.
2. In that same window, open `https://www.youtube.com/robots.txt` and export the youtube.com cookies
   in Netscape format with a cookies.txt extension.
3. Close the private window without using it again, so the browser never rotates those cookies.

ytct writes the cookies YouTube updates during each run back to the `--cookies` file, which keeps the file current.

Alternatively, `--cookies-from-browser firefox` reads fresh cookies from your normal browser on every run.
This needs `pip install yt-dlp`. Chrome and Edge on Windows encrypt their cookies in a way yt-dlp usually can't
read, but Firefox works.

## Use from Python

`ytct.py` can be imported (put this folder on `sys.path`, or keep your script next to it). Importing it
does nothing by itself.

```python
import ytct

with ytct.Downloader(directory="./posts", cookies="cookies.txt", dates=True, ignore_errors=True) as downloader:
    result = downloader.download("https://www.youtube.com/@NinomaeInanis/posts")
    result.extend(downloader.download_post("UgkxLOIj6t4aJB35Fk5NSwJ190a2hpkPNnTq"))

print(result.downloaded)   # post ids written
print(result.skipped)      # already in the archive (or --skip-download)
print(result.failed)       # [Failure(item=post id, error=exception), ...]
print(result.files)        # every file written

# one-off call; log=None silences output, or pass your own log(component, message, end="\n")
result = ytct.download(["UC1uv2Oq6kNxgATlCiez59hw"], directory="./posts", log=None)
```

The options are the same as the command line flags (`ytct.Options` lists them). Errors are raised as
subclasses of `ytct.YtctError` (`InvalidLinkError`, `ChannelNotFoundError`, `PostUnavailableError`, …)
instead of exiting. With `ignore_errors=True`, failures of single posts go into `result.failed` instead.
Leaving the `with` block (or calling `close()`) writes updated cookies back to the cookies file.

All downloaders in one Python process share a single HTTP session, so they also share cookies. The most
recently created one sets them.

## Tests

The offline tests need no network:

```sh
pip install pytest
python -m pytest tests youtube-community-tab/tests/test_offline.py
```

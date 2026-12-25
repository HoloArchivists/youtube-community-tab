import copy
import json
import re
from base64 import urlsafe_b64encode

from .helpers.clean_items import clean_content_text, clean_backstage_attachment, strip_tracking
from .helpers.utils import (
    safely_get_value_from_key, search_key, get_auth_headers, get_client_version, get_browse_endpoint, get_api_key, update_ytcfg
)
from .helpers.timestamps import timestamp_from_action_menu, publish_date_from_post_page, parse_iso_datetime
from .requests_handler import requests_cache
from .comment import Comment


# "Like this post along with 5,961 other people" (requests are made in English)
LIKE_LABEL_REGEX = re.compile(r"along with ([0-9][0-9,.\u00a0\u202f ]*) other (?:people|person)")


def like_count_from_action_buttons(action_buttons):
    """Exact like count from the like button's label, or None.

    The label counts the people *other than* the viewer, so when the logged-in
    viewer has liked the post one is added back. That gives every viewer the
    same total, and the viewer's own like never shows in the archive."""
    like_button = safely_get_value_from_key(action_buttons, "commentActionButtonsRenderer", "likeButton", "toggleButtonRenderer")
    if not isinstance(like_button, dict):
        return None
    label = safely_get_value_from_key(like_button, "accessibilityData", "accessibilityData", "label")
    if not label:
        label = safely_get_value_from_key(like_button, "accessibility", "label")
    match = LIKE_LABEL_REGEX.search(label) if isinstance(label, str) else None
    if not match:
        return None
    count = int(re.sub(r"[^0-9]", "", match.group(1)))
    if like_button.get("isToggled") is True:
        count += 1
    return count


class PostNotAvailableError(Exception):
    """YouTube returned an error page instead of the post."""


class Post(object):
    FORMAT_URLS = {
        "POST": "https://www.youtube.com/post/{}",
        # Fallback only: the key and client version are read from each loaded page's ytcfg when available
        "BROWSE_ENDPOINT": "https://www.youtube.com/youtubei/v1/browse?key=AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8",
        "CREATE_COMMENT_ENDPOINT": "https://www.youtube.com/youtubei/v1/comment/create_comment?key={}&prettyPrint=false"
    }

    REGEX = {
        "YT_INITIAL_DATA": r"ytInitialData = ({(?:(?:.|\n)*)?});</script>"
    }

    # Key YouTube uses for the message shown when a repost's original post was deleted
    DELETED_ORIGINAL_MESSAGE_KEY = "originalPostDeletedMessage"

    def __init__(self, post_id, channel_id, author=None, content_text=None, backstage_attachment=None, vote_count=None, sponsor_only_badge=None, published_time_text=None, original_post=None,
                 comment_count=None, like_count=None, original_post_unavailable=None):
        self.post_id = post_id
        self.channel_id = channel_id
        self.author = author
        self.content_text = content_text
        self.backstage_attachment = backstage_attachment
        self.vote_count = vote_count
        self.sponsor_only_badge = sponsor_only_badge
        self.published_time_text = published_time_text
        self.original_post = original_post
        # Same for every viewer, so safe to archive
        self.comment_count = comment_count  # YouTube's text object, e.g. {"simpleText": "35", "accessibility": ...}
        self.like_count = like_count  # exact number of likes (vote_count is rounded)
        self.original_post_unavailable = original_post_unavailable  # YouTube's message when a repost's original was deleted

        # Not part of as_json()
        self.is_shared = False  # True for reposts
        self.published_timestamp = None  # exact publish time (Unix seconds) when available
        self.published_date = None  # exact publish time as YouTube's ISO 8601 string, when available

        self.first = True
        self.comments = []
        self.comments_continuation_token = None
        self.click_tracking_params = None
        self.visitor_data = None
        self.session_index = "0"

    def as_json(self):
        return {
            "post_id": self.post_id,
            "channel_id": self.channel_id,
            "author": self.author,
            "content_text": self.content_text,
            "backstage_attachment": self.backstage_attachment,
            "vote_count": self.vote_count,
            "sponsor_only_badge": self.sponsor_only_badge,
            "original_post": self.original_post and self.original_post.as_json(),
            # added later; everything above keeps its original order and content
            "comment_count": self.comment_count,
            "like_count": self.like_count,
            "original_post_deleted_message": self.original_post_unavailable
        }

    def get_published_string(self):
        return self.published_time_text

    def get_published_timestamp(self):
        """Exact publish time in Unix seconds, or None if YouTube didn't provide it."""
        if self.published_timestamp is None and self.published_date:
            parsed = parse_iso_datetime(self.published_date)
            if parsed:
                return int(parsed.timestamp())
        return self.published_timestamp

    @staticmethod
    def _get_post_page(post_id, expire_after=0):
        post_url = Post.FORMAT_URLS["POST"].format(post_id)
        headers = {
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": post_url
        }
        headers.update(get_auth_headers(requests_cache.cookies))

        r = requests_cache.get(post_url, expire_after=expire_after, headers=headers)
        update_ytcfg(r.text)

        m = re.findall(Post.REGEX["YT_INITIAL_DATA"], r.text)
        if not m:
            raise PostNotAvailableError(f"[Can't find yt_initial_data for post {post_id} (HTTP {r.status_code})]")
        return json.loads(m[0])

    @staticmethod
    def from_post_id(post_id, expire_after=0):
        data = Post._get_post_page(post_id, expire_after=expire_after)
        community_tab = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"][0]
        community_tab_items = Post.get_items_from_community_tab(community_tab)

        if "backstagePostThreadRenderer" not in safely_get_value_from_key(community_tab_items, 0, default={}):
            # YouTube shows an error page instead of the post (deleted, private, or a broken repost)
            message = safely_get_value_from_key(community_tab_items, 0, "backgroundPromoRenderer", "title", "simpleText") \
                or safely_get_value_from_key(community_tab_items, 0, "messageRenderer", "text", "runs", 0, "text") \
                or "the post page has no post"
            raise PostNotAvailableError(f"YouTube can't show post {post_id}: {message}")

        post_data = community_tab_items[0]["backstagePostThreadRenderer"]["post"]

        post = Post.from_data(post_data)
        post.published_date = publish_date_from_post_page(data)
        try:
            post.get_first_continuation_token(data)
            post.get_click_tracking_params(data)
        except (KeyError, IndexError, TypeError):
            # comments are disabled or hidden, there is nothing to load
            post.comments_continuation_token = False
        post.visitor_data = safely_get_value_from_key(data, "responseContext", "webResponseContextExtensionData", "ytConfigData", "visitorData")
        post.session_index = str(
            safely_get_value_from_key(data, "responseContext", "webResponseContextExtensionData", "ytConfigData", "sessionIndex", default="")
        )

        return post

    @staticmethod
    def fetch_published_date(post_id, expire_after=0):
        """Load the post page and return its ISO 8601 publish date, or None.
        One extra request; works without login (not available for reposts)."""
        return publish_date_from_post_page(Post._get_post_page(post_id, expire_after=expire_after))

    def __str__(self):
        return json.dumps(self.as_json(), indent=4)

    def __repr__(self):
        return self.__str__()

    def get_thumbnails(self):
        # Returns a list of the thumbnails in different resolutions of
        # all images present in the post
        thumbnails = []

        if self.backstage_attachment is not None:
            renderer_key = list(self.backstage_attachment.keys())[0]

            if renderer_key == "videoRenderer":
                thumbnails = [self.backstage_attachment[renderer_key]["thumbnail"]["thumbnails"]]
            elif renderer_key == "backstageImageRenderer":
                thumbnails = [self.backstage_attachment[renderer_key]["image"]["thumbnails"]]
            elif renderer_key == "postMultiImageRenderer":
                thumbnails = [img["backstageImageRenderer"]["image"]["thumbnails"] for img in self.backstage_attachment[renderer_key]["images"]]
            elif renderer_key == "pollRenderer":
                print("[There is nothing implemented for polls]")
                thumbnails = []
            else:
                raise Exception("There is no implementation for renderer_key={renderer_key} yet")

        return thumbnails

    def get_first_continuation_token(self, data):
        self.comments_continuation_token = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"][0]["tabRenderer"]["content"]["sectionListRenderer"][
            "contents"][1]["itemSectionRenderer"]["contents"][0]["continuationItemRenderer"]["continuationEndpoint"]["continuationCommand"]["token"]

    def get_click_tracking_params(self, data):
        self.click_tracking_params = data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"][0]["tabRenderer"]["content"]["sectionListRenderer"][
            "contents"][1]["itemSectionRenderer"]["contents"][0]["continuationItemRenderer"]["continuationEndpoint"]["clickTrackingParams"]

    def load_comments(self, expire_after=0):
        headers = {
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": Post.FORMAT_URLS["POST"].format(self.post_id)
        }

        # Add authorization header
        headers.update(get_auth_headers(requests_cache.cookies))

        if self.comments_continuation_token is None:
            try:
                r = requests_cache.get(Post.FORMAT_URLS["POST"].format(self.post_id), expire_after=expire_after, headers=headers)
                update_ytcfg(r.text)

                m = re.findall(Post.REGEX["YT_INITIAL_DATA"], r.text)
                data = json.loads(m[0])

                self.get_first_continuation_token(data)
                self.get_click_tracking_params(data)
                self.visitor_data = data["responseContext"]["webResponseContextExtensionData"]["ytConfigData"]["visitorData"]
                self.session_index = str(data["responseContext"]["webResponseContextExtensionData"]["ytConfigData"]["sessionIndex"])
                self.load_comments(expire_after=expire_after)
            except Exception as e:
                print("[Some non-expected exception, probably caused by requests...]")
                raise e
        elif self.comments_continuation_token is not False:
            headers.update(
                {
                    "X-Goog-AuthUser": self.session_index,
                    "X-Origin": "https://www.youtube.com",
                    "X-Youtube-Client-Name": "1",
                    "X-Youtube-Client-Version": get_client_version()
                }
            )

            json_body = {
                "context": {
                    "client": {
                        "clientName": "WEB",
                        "clientVersion": get_client_version(),
                        "originalUrl": Post.FORMAT_URLS["POST"].format(self.post_id),
                        "visitorData": self.visitor_data
                    }
                },
                "continuation": self.comments_continuation_token,
                "clickTracking": {"clickTrackingParams": self.click_tracking_params}
            }

            r = requests_cache.post(get_browse_endpoint(), json=json_body, expire_after=expire_after, headers=headers)

            data = r.json()
            if self.first:
                if "continuationItems" not in data["onResponseReceivedEndpoints"][1]["reloadContinuationItemsCommand"]:
                    # There are no comments
                    continuation_items = []
                else:
                    append = data["onResponseReceivedEndpoints"][1]["reloadContinuationItemsCommand"]
                    continuation_items = safely_get_value_from_key(append, "continuationItems", default=[])
                    self.first = False
            else:
                append = data["onResponseReceivedEndpoints"][0]["appendContinuationItemsAction"]
                continuation_items = safely_get_value_from_key(append, "continuationItems", default=[])

            self.click_tracking_params = data["trackingParams"]
            self.append_comments_from_items(continuation_items)

    def append_comments_from_items(self, items):
        there_is_no_continuation_token = True
        for item in items:
            kind = list(item.keys())[0]

            if kind == "commentThreadRenderer":
                self.comments.append(
                    Comment.from_data(
                        item[kind]["comment"]["commentRenderer"],
                        self.post_id,
                        self.channel_id,
                        safely_get_value_from_key(
                            item[kind],
                            "replies",
                            "commentRepliesRenderer",
                            "contents",
                            0,
                            "continuationItemRenderer",
                            "continuationEndpoint",
                            "continuationCommand",
                            "token"
                        ),
                        safely_get_value_from_key(
                            item[kind],
                            "replies",
                            "commentRepliesRenderer",
                            "contents",
                            0,
                            "continuationItemRenderer",
                            "continuationEndpoint",
                            "clickTrackingParams"
                        ),
                        self.visitor_data,
                        self.session_index
                    )
                )
            elif kind == "continuationItemRenderer":
                self.comments_continuation_token = item[kind]["continuationEndpoint"]["continuationCommand"]["token"]
                there_is_no_continuation_token = False

        if there_is_no_continuation_token:
            self.comments_continuation_token = False

    def get_text(self):
        runs = safely_get_value_from_key(self.content_text, "runs", default=[])

        if self.content_text is not None:
            return "\n".join([run["text"] for run in runs])
        return None

    def get_create_comment_params(self):
        if self.channel_id is None or self.post_id is None:
            return None

        params = [
            b"*\x02\b\x00P\x01\xA2\x01",
            len(self.post_id).to_bytes(1, "big"),
            self.post_id.encode(),
            b"\xAA\x01",
            len(self.channel_id).to_bytes(1, "big"),
            self.channel_id.encode(),
        ]

        params = urlsafe_b64encode(b"".join(params)).decode().replace("=", "%3D")

        return params

    def create_comment(self, comment_text):
        headers = {
            "Accept-Language": "en-US,en;q=0.9",
            "x-origin": "https://www.youtube.com"
        }

        headers.update(get_auth_headers(requests_cache.cookies))

        json_body = {
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": get_client_version(),
                },
            },
            "createCommentParams": self.get_create_comment_params(),
            "commentText": comment_text
        }

        r = requests_cache.post(
            Post.FORMAT_URLS["CREATE_COMMENT_ENDPOINT"].format(get_api_key()),
            json=json_body,
            headers=headers
        )

        try:
            data = r.json()
            comment_id = search_key("comment", data)[0][1]["commentRenderer"]["commentId"]

            return Comment.from_ids(comment_id, self.post_id, self.channel_id)
        except Exception as e:
            raise e

    @staticmethod
    def from_data(post_data):
        is_shared = False
        original_post_unavailable = None
        if "sharedPostRenderer" in post_data:
            is_shared = True
            data = post_data["sharedPostRenderer"]
            data["contentText"] = data.pop("content")
            data["authorText"] = data.pop("displayName")
            data["authorEndpoint"] = data.pop("endpoint")
            # reposts call the author's picture "thumbnail"
            if "authorThumbnail" not in data and "thumbnail" in data:
                data["authorThumbnail"] = data["thumbnail"]

            original_post_data = data.get("originalPost")
            if original_post_data is not None:
                data["originalPost"] = Post.from_data(original_post_data)
            else:
                # the original post was deleted, YouTube only sends a message instead
                original_post_unavailable = data.get(Post.DELETED_ORIGINAL_MESSAGE_KEY) or "original post is not available"

        elif "backstagePostRenderer" in post_data:
            data = post_data["backstagePostRenderer"]
        else:
            raise NotImplementedError(f"[post_kind={list(post_data.keys())[0]} is not implemented yet!]")

        data["channelId"] = data["authorEndpoint"]["browseEndpoint"]["browseId"]

        # clean the author cause it's different here for some reason
        for item in data["authorText"]["runs"]:
            item["browseEndpoint"] = item["navigationEndpoint"]["browseEndpoint"]
            item["browseEndpoint"]["url"] = item["navigationEndpoint"]["commandMetadata"]["webCommandMetadata"]["url"]
            item.pop("navigationEndpoint")
        data["authorEndpoint"]["browseId"] = data["authorEndpoint"]["browseEndpoint"]["browseId"]
        author_url = data["authorEndpoint"]["commandMetadata"]["webCommandMetadata"]["url"]
        data["authorEndpoint"]["url"] = author_url
        for value in ["clickTrackingParams", "commandMetadata", "browseEndpoint"]:
            data["authorEndpoint"].pop(value, None)

        # everything archived goes through strip_tracking: tracking tokens could tie the archive to
        # the session that downloaded it. Nothing that depends on the viewer (own like/dislike,
        # vote status, report menu) is archived.
        post = Post(
            data["postId"],
            channel_id=data["channelId"],
            author=strip_tracking({
                "authorText": safely_get_value_from_key(data, "authorText"),
                "authorThumbnail": safely_get_value_from_key(data, "authorThumbnail"),
                "authorEndpoint": safely_get_value_from_key(data, "authorEndpoint")
            }),
            content_text=strip_tracking(clean_content_text(safely_get_value_from_key(data, "contentText"))),
            backstage_attachment=strip_tracking(clean_backstage_attachment(safely_get_value_from_key(data, "backstageAttachment", default=None))),
            vote_count=strip_tracking(safely_get_value_from_key(data, "voteCount")),
            sponsor_only_badge=strip_tracking(safely_get_value_from_key(data, "sponsorsOnlyBadge", default=None)),
            published_time_text=safely_get_value_from_key(data, "publishedTimeText", "runs", 0, "text", default=None),
            original_post=safely_get_value_from_key(data, "originalPost", default=None),
            comment_count=strip_tracking(copy.deepcopy(safely_get_value_from_key(
                data, "actionButtons", "commentActionButtonsRenderer", "replyButton", "buttonRenderer", "text", default=None
            ))),
            like_count=like_count_from_action_buttons(data.get("actionButtons")),
            original_post_unavailable=original_post_unavailable
        )

        post.is_shared = is_shared
        post.published_timestamp = timestamp_from_action_menu(data.get("actionMenu"), post.published_time_text)
        post.raw_data = data

        return post

    @staticmethod
    def get_items_from_community_tab(tab):
        try:
            return tab["tabRenderer"]["content"]["sectionListRenderer"]["contents"][0]["itemSectionRenderer"]["contents"]
        except Exception as e:
            print("[Can't get the contents from the tab]")
            raise e

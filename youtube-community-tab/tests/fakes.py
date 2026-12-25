"""Builders for synthetic YouTube responses used by the offline tests.

The shapes match what YouTube sent in November 2026; no real account or
cookie data is stored here.
"""
import base64
import copy


def _varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def pb_bytes(field, payload):
    if isinstance(payload, str):
        payload = payload.encode()
    return _varint((field << 3) | 2) + _varint(len(payload)) + payload


def pb_int(field, value):
    return _varint(field << 3) + _varint(value)


def b64(data):
    return base64.urlsafe_b64encode(data).decode()


def report_params(post_id, channel_id, timestamp):
    """A Report menu params blob laid out like YouTube's: 117 -> 3 (base64) -> 9 -> 6 -> 5 -> 1."""
    inner = (
        pb_bytes(3, post_id)
        + pb_int(5, 2)
        + pb_bytes(9, pb_int(1, 2) + pb_bytes(6, pb_int(1, 3) + pb_bytes(5, pb_int(1, timestamp))))
        + pb_bytes(11, channel_id)
    )
    outer = pb_bytes(117, pb_int(1, 3) + pb_bytes(2, post_id) + pb_bytes(3, b64(inner)))
    return b64(outer).replace("=", "%3D")


def action_menu(params):
    return {
        "menuRenderer": {
            "items": [{
                "menuServiceItemRenderer": {
                    "text": {"simpleText": "Report"},
                    "serviceEndpoint": {
                        "clickTrackingParams": "tracking",
                        "showEngagementPanelEndpoint": {
                            "identifier": {"tag": "PAabuse_report"},
                            "globalConfiguration": {"params": params},
                        },
                    },
                }
            }]
        }
    }


CHANNEL_ID = "UC0000000000000000000001"


def _author(channel_id=CHANNEL_ID, name="Test Channel"):
    endpoint = {
        "clickTrackingParams": "tracking",
        "commandMetadata": {"webCommandMetadata": {"url": "/@test", "webPageType": "WEB_PAGE_TYPE_CHANNEL"}},
        "browseEndpoint": {"browseId": channel_id, "canonicalBaseUrl": "/@test"},
    }
    runs = [{"text": name, "navigationEndpoint": copy.deepcopy(endpoint)}]
    return runs, endpoint


def action_buttons(likes_label="Like this post along with 5,961 other people", comments="35", liked=False):
    """commentActionButtonsRenderer as YouTube sends it (only the parts that matter)."""
    return {"commentActionButtonsRenderer": {
        "likeButton": {"toggleButtonRenderer": {
            "isToggled": liked,
            "accessibilityData": {"accessibilityData": {"label": likes_label}},
            "toggledAccessibilityData": {"accessibilityData": {"label": "Unlike"}},
            "trackingParams": "tracking",
        }},
        "dislikeButton": {"toggleButtonRenderer": {"isToggled": False}},
        "replyButton": {"buttonRenderer": {
            "text": {"accessibility": {"accessibilityData": {"label": f"{comments} comments"}}, "simpleText": comments},
            "trackingParams": "tracking",
        }},
        "trackingParams": "tracking",
    }}


def backstage_post(post_id="UgkxTESTPOST0000000000000000000001", text="hello", published="1 month ago",
                   timestamp=None, attachment=None, channel_id=CHANNEL_ID, buttons=None):
    runs, endpoint = _author(channel_id)
    data = {
        "postId": post_id,
        "authorText": {"runs": runs},
        "authorThumbnail": {"thumbnails": [{"url": "//yt3.example/a.jpg"}]},
        "authorEndpoint": endpoint,
        "contentText": {"runs": [{"text": text}]},
        "publishedTimeText": {"runs": [{"text": published}]},
        "voteCount": {"simpleText": "12"},
        "voteStatus": "INDIFFERENT",
    }
    if buttons is not None:
        data["actionButtons"] = buttons
    if attachment is not None:
        data["backstageAttachment"] = attachment
    if timestamp is not None:
        data["actionMenu"] = action_menu(report_params(post_id, channel_id, timestamp))
    return {"backstagePostRenderer": data}


def shared_post(post_id="UgwTESTSHARE0000000000000001", original=None, published="shared 6 years ago", timestamp=None,
                channel_id=CHANNEL_ID):
    """A repost. With original=None it looks like a repost of a deleted post."""
    runs, endpoint = _author(channel_id)
    data = {
        "displayName": {"runs": runs},
        "thumbnail": {"thumbnails": [{"url": "//yt3.example/a.jpg"}]},
        "endpoint": endpoint,
        "content": {"runs": [{"text": "ty!"}]},
        "publishedTimeText": {"runs": [{"text": published}]},
        "postId": post_id,
    }
    if original is None:
        data["originalPostDeletedMessage"] = "This post is no longer available."
    else:
        data["originalPost"] = original
    if timestamp is not None:
        data["actionMenu"] = action_menu(report_params(post_id, channel_id, timestamp))
    return {"sharedPostRenderer": data}


def image_attachment(url="https://yt3.example/image=s640"):
    return {"backstageImageRenderer": {"image": {"thumbnails": [{"url": url}]}, "trackingParams": "tracking"}}

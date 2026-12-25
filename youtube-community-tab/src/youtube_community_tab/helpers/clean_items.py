from urllib.parse import parse_qs, unquote, urlparse
from .utils import safely_get_value_from_key as safe
from .utils import safely_pop_value_from_key as safe_pop


# lots of returned objects are full of tracking params, client data, duplicate info, etc. this sorta trims the fat.
def clean_content_text(content):
    for item in safe(content, "runs", default=[]):
        if "navigationEndpoint" in item:
            # traditional links
            if "urlEndpoint" in item["navigationEndpoint"]:
                url = item["navigationEndpoint"]["urlEndpoint"]["url"]
                # replace redirects with direct links
                if url.startswith("https://www.youtube.com/redirect"):
                    parsed_url = urlparse(url)
                    redirect_url = parse_qs(parsed_url.query)["q"][0]
                    url = unquote(redirect_url)
                item["urlEndpoint"] = {"url": url}
                item.pop("navigationEndpoint")
            # hashtags
            elif "browseEndpoint" in item["navigationEndpoint"]:
                item.pop("loggingDirectives", None)
                safe_pop(item, "navigationEndpoint", "browseEndpoint", "params")
                item["browseEndpoint"] = item["navigationEndpoint"]["browseEndpoint"]
                item["browseEndpoint"]["url"] = item["navigationEndpoint"]["commandMetadata"]["webCommandMetadata"]["url"]
                item.pop("navigationEndpoint")
            # links to youtube videos: the playback config holds a googlevideo.com url with the
            # downloader's ip address, the same block is already removed from video attachments
            elif "watchEndpoint" in item["navigationEndpoint"]:
                safe_pop(item, "navigationEndpoint", "watchEndpoint", "watchEndpointSupportedOnesieConfig")
    return content


# keys holding per-request tracking tokens (request time and a request id YouTube can tie to the
# session that downloaded the post); they carry nothing about the post itself
TRACKING_KEYS = ("trackingParams", "clickTrackingParams")


def strip_tracking(obj):
    """Remove tracking tokens from a cleaned object, in place. Returns obj."""
    if isinstance(obj, dict):
        for key in TRACKING_KEYS:
            obj.pop(key, None)
        for value in obj.values():
            strip_tracking(value)
    elif isinstance(obj, list):
        for value in obj:
            strip_tracking(value)
    return obj


def clean_backstage_attachment(attachment):
    if attachment:
        if "pollRenderer" in attachment:
            for choice in attachment["pollRenderer"]["choices"]:
                for value in [
                    "selectServiceEndpoint",
                    "deselectServiceEndpoint",
                    "voteRatioIfSelected",
                    "votePercentageIfSelected",
                    "voteRatioIfNotSelected",
                    "votePercentageIfNotSelected"
                ]:
                    safe_pop(choice, value)
        elif "videoRenderer" in attachment:
            safe_pop(attachment, "videoRenderer", "navigationEndpoint", "watchEndpoint", "watchEndpointSupportedOnesieConfig")
            attachment["videoRenderer"]["watchEndpoint"] = safe(attachment, "videoRenderer", "navigationEndpoint", "watchEndpoint", default={})
            attachment["videoRenderer"]["watchEndpoint"]["url"] = safe(
                attachment, "videoRenderer", "navigationEndpoint", "commandMetadata", "webCommandMetadata", "url"
            )

            # runs that don't link to a channel (e.g. "A and B" on collaboration videos, which opens a
            # "Collaborators" dialog) are left as YouTube sent them
            for long_by_line in safe(attachment, "videoRenderer", "longBylineText", "runs", default=[]):
                if safe(long_by_line, "navigationEndpoint", "browseEndpoint") is not None:
                    long_by_line["browseEndpoint"] = long_by_line["navigationEndpoint"]["browseEndpoint"]
                    long_by_line.pop("navigationEndpoint")

            for short_by_line in safe(attachment, "videoRenderer", "shortBylineText", "runs", default=[]):
                if safe(short_by_line, "navigationEndpoint", "browseEndpoint") is not None:
                    short_by_line["browseEndpoint"] = short_by_line["navigationEndpoint"]["browseEndpoint"]
                    short_by_line.pop("navigationEndpoint")

            for author in safe(attachment, "videoRenderer", "ownerText", "runs", default=[]):
                if safe(author, "navigationEndpoint", "browseEndpoint") is not None:
                    author["browseEndpoint"] = author["navigationEndpoint"]["browseEndpoint"]

            for value in [
                "publishedTimeText",
                "navigationEndpoint",
                "trackingParams",
                "showActionMenu",
                "menu",
                "channelThumbnailSupportedRenderers",
                "thumbnailOverlays"
            ]:
                safe_pop(attachment, "videoRenderer", value)
        elif "backstageImageRenderer" in attachment:
            safe_pop(attachment, "backstageImageRenderer", "trackingParams")
        elif "postMultiImageRenderer" in attachment:
            for image in attachment["postMultiImageRenderer"]["images"]:
                safe_pop(image, "backstageImageRenderer", "trackingParams")
        return attachment
    return None

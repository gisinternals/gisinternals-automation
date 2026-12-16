"""Read Microsoft channel and redistributable availability metadata."""

import re
from urllib.parse import urlsplit


MICROSOFT_HOSTS = frozenset({"aka.ms", "download.visualstudio.microsoft.com"})


def _required_string(record, key, description):
    value = record.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{description} must provide a non-empty {key}.")
    return value.strip()


def _microsoft_url(value, description):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{description} must provide a Microsoft HTTPS URL.")
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or parts.hostname not in MICROSOFT_HOSTS
        or parts.username is not None
        or parts.password is not None
        or parts.port not in (None, 443)
    ):
        raise ValueError(f"{description} must provide a Microsoft HTTPS URL.")
    return value


def _find_one(items, description, **fields):
    if not isinstance(items, list):
        raise ValueError(f"{description} must be in an array.")
    matches = [
        item
        for item in items
        if isinstance(item, dict)
        and all(item.get(key) == value for key, value in fields.items())
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one {description}, found {len(matches)}.")
    return matches[0]


def _observe_channel(source_url, fetch_json):
    payload, resolved_url = fetch_json(source_url, MICROSOFT_HOSTS)
    if not isinstance(payload, dict) or not isinstance(payload.get("info"), dict):
        raise ValueError(f"The channel at {source_url} must provide channel info.")

    info = payload["info"]
    catalog = _find_one(
        payload.get("channelItems"),
        "Visual Studio catalog",
        id="Microsoft.VisualStudio.Manifests.VisualStudio",
        type="Manifest",
    )
    manifest = _find_one(
        catalog.get("payloads"),
        "VisualStudio.vsman payload",
        fileName="VisualStudio.vsman",
    )
    advertised_sha256 = _required_string(manifest, "sha256", "The catalog payload")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", advertised_sha256):
        raise ValueError("The catalog payload must advertise a valid SHA-256 digest.")

    return {
        "sourceUrl": source_url,
        "resolvedUrl": _microsoft_url(resolved_url, "The resolved channel"),
        "productDisplayVersion": _required_string(info, "productDisplayVersion", "Channel info"),
        "buildVersion": _required_string(info, "buildVersion", "Channel info"),
        "catalog": {
            "version": _required_string(catalog, "version", "The Visual Studio catalog"),
            "url": _microsoft_url(manifest.get("url"), "The catalog payload"),
            "advertisedSha256": advertised_sha256.lower(),
        },
    }


def _optional_header(headers, name):
    value = headers.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Invalid {name} response header.")
    return value.strip() or None


def _observe_redistributable_link(source_url, fetch_head):
    headers, resolved_url = fetch_head(source_url, MICROSOFT_HOSTS)
    length = _optional_header(headers, "content-length")
    if length is not None and not re.fullmatch(r"[0-9]+", length):
        raise ValueError("Invalid content-length response header.")

    return {
        "sourceUrl": source_url,
        "resolvedUrl": _microsoft_url(resolved_url, "The resolved redistributable"),
        "etag": _optional_header(headers, "etag"),
        "lastModified": _optional_header(headers, "last-modified"),
        "contentLength": int(length) if length is not None else None,
    }


def collect_microsoft(entry, fetch_json, fetch_head):
    """Observe Visual Studio channels and HEAD responses for installer links."""
    return {
        "visualStudioChannels": {
            channel: _observe_channel(url, fetch_json)
            for channel, url in entry["channels"].items()
        },
        "redistributableLinks": {
            target: _observe_redistributable_link(url, fetch_head)
            for target, url in entry["installerLinks"].items()
        },
    }

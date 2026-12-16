#!/usr/bin/env python3
"""Collect and compare upstream observations for the GISInternals catalog."""

import argparse
from datetime import datetime, timezone
import hashlib
import html
from http.client import HTTPException
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from component_catalog import GITHUB_HOSTS, GIT_SHA, VERSION, load_catalog, release_comparison, runtime_versions
from upstream_microsoft import MICROSOFT_HOSTS, collect_microsoft


USER_AGENT = "GISInternals upstream update monitor"
JSON_LIMIT = 2 * 1024 * 1024


def check_url(url, allowed_hosts):
    endpoint = urlsplit(url)
    if (endpoint.scheme != "https" or endpoint.hostname not in allowed_hosts
            or endpoint.username is not None or endpoint.password is not None
            or endpoint.port not in (None, 443)):
        raise ValueError(f"Unexpected metadata endpoint: {url}")


class MetadataRedirects(HTTPRedirectHandler):
    def __init__(self, allowed_hosts):
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, request, response, code, message, headers, new_url):
        check_url(new_url, self.allowed_hosts)
        if request.get_method() == "GET" and self.allowed_hosts == MICROSOFT_HOSTS:
            if not urlsplit(new_url).path.lower().endswith((".chman", "/channel")):
                raise ValueError("Unexpected Microsoft channel redirect.")
        # Preserve HEAD and let urllib set the Host header for the new URL.
        return Request(new_url, headers=request.headers, method=request.get_method())


def fetch_metadata(url, allowed_hosts, method):
    check_url(url, allowed_hosts)
    opener = build_opener(MetadataRedirects(allowed_hosts))
    request = Request(url, headers={"User-Agent": USER_AGENT}, method=method)
    token = os.environ.get("UPSTREAM_GITHUB_TOKEN")
    if token and urlsplit(url).hostname == "api.github.com":
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with opener.open(request, timeout=30) as response:
        final_url = response.geturl()
        check_url(final_url, allowed_hosts)
        if method == "HEAD":
            return {key.lower(): value for key, value in response.headers.items()}, final_url
        data = response.read(JSON_LIMIT + 1)
        if len(data) > JSON_LIMIT:
            raise ValueError(f"Metadata response exceeded the size limit: {url}")
        return json.loads(data), final_url


def fetch_json(url, allowed_hosts):
    return fetch_metadata(url, allowed_hosts, "GET")


def fetch_head(url, allowed_hosts):
    return fetch_metadata(url, allowed_hosts, "HEAD")


def git_object(value):
    if not isinstance(value, dict) or not GIT_SHA.fullmatch(value.get("sha", "")):
        raise ValueError("The upstream Git object has an invalid SHA.")
    return value


def collect_release(repository, get_json):
    api = f"https://api.github.com/repos/{repository}"
    release, _ = get_json(f"{api}/releases/latest", GITHUB_HOSTS)
    tag = release["tag_name"]
    if (not tag.startswith("v") or not VERSION.fullmatch(tag[1:])
            or release["draft"] is not False or release["prerelease"] is not False):
        raise ValueError(f"{repository} did not identify a stable version tag.")

    ref, _ = get_json(f"{api}/git/ref/tags/{tag}", GITHUB_HOSTS)
    if ref["ref"] != f"refs/tags/{tag}":
        raise ValueError("The upstream Git reference does not match the release tag.")
    target = git_object(ref["object"])
    if target["type"] == "tag":
        annotated, _ = get_json(f"{api}/git/tags/{target['sha']}", GITHUB_HOSTS)
        if annotated["tag"] != tag:
            raise ValueError("The annotated tag name does not match the release tag.")
        target = git_object(annotated["object"])
    if target["type"] != "commit":
        raise ValueError("The stable tag does not resolve to a commit.")

    return {
        "tag": tag,
        "commit": target["sha"],
        "releasedAt": release["published_at"],
        "releaseUrl": f"https://github.com/{repository}/releases/tag/{tag}",
        "releaseNotesSha256": hashlib.sha256((release.get("body") or "").encode("utf-8")).hexdigest(),
    }


def make_snapshot():
    catalog = load_catalog()
    sources = {}
    components = {}
    for name, entry in catalog.items():
        key = entry["sourceKey"]
        details = {
            "id": name,
            "repository": entry["repository"],
            "dependents": [other for other, item in catalog.items() if name in item["dependsOn"]],
        }
        if entry["monitor"] == "github-release":
            sources[key] = collect_release(entry["upstream"], fetch_json)
            details.update(release_comparison(entry, sources[key], fetch_json))
        else:
            sources[key] = collect_microsoft(entry, fetch_json, fetch_head)
            details.update(runtime_versions(entry, fetch_json))
        components[key] = details
    return {
        "schemaVersion": 1,
        "observedAtUtc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "sources": sources,
        "components": components,
    }


def field_changes(previous, current, prefix=""):
    for key in sorted(previous.keys() | current.keys()):
        path = f"{prefix}.{key}" if prefix else key
        before, after = previous.get(key), current.get(key)
        if isinstance(before, dict) and isinstance(after, dict):
            yield from field_changes(before, after, path)
        elif before != after or (key in previous) != (key in current):
            yield {"field": path, "before": before, "after": after}


def compare_snapshots(previous, current):
    changes = []
    status = "baseline"
    if previous is not None:
        # A newly registered source starts its own history. Pin edits are project decisions.
        for key in sorted(previous["sources"].keys() & current["sources"].keys()):
            changes.extend(field_changes(previous["sources"][key], current["sources"][key], key))
        status = "changed" if changes else "unchanged"
    return {
        "schemaVersion": 1,
        "status": status,
        "previousObservedAtUtc": None if previous is None else previous["observedAtUtc"],
        "observedAtUtc": current["observedAtUtc"],
        "changes": changes,
    }


def read_snapshot(path):
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(snapshot, dict) or snapshot.get("schemaVersion") != 1
            or not isinstance(snapshot.get("observedAtUtc"), str)
            or not isinstance(snapshot.get("sources"), dict)):
        raise ValueError(f"The previous snapshot has an unsupported structure: {path}")
    sources = snapshot["sources"]
    if (not sources or not all(isinstance(source, dict) and source for source in sources.values())
            or not sources.get("zlib", {}).get("tag") or not sources.get("zlib", {}).get("commit")
            or not isinstance(sources.get("microsoft", {}).get("visualStudioChannels"), dict)
            or not isinstance(sources.get("microsoft", {}).get("redistributableLinks"), dict)):
        raise ValueError(f"Missing upstream evidence in {path}.")
    return snapshot


def component_summary(component, source):
    repo = f"https://github.com/{component['repository']}/blob/main"
    if "sourceLock" in component:
        lock = component["sourceLock"]
        return [
            f"- {component['id']} stable release [{source['tag']}]({source['releaseUrl']}) "
            f"at `{source['commit']}`.",
            f"  - [Build pin]({repo}/{lock['path']}) `{lock['tag']}` at `{lock['commit']}` "
            f"({component['comparison']}).",
        ]
    lines = []
    for key, name in (("vs2022Current", "Visual Studio 2022"), ("vsStable", "Visual Studio Stable")):
        channel = source["visualStudioChannels"][key]
        lines.append(f"- {name} channel <code>{html.escape(channel['productDisplayVersion'])}</code>.")
    lines.append("- VC14 installer links checked by HEAD.")
    for target, manifest in component["manifests"].items():
        minimum = manifest["requiredMinimum"] or "pending"
        tested = manifest["testedInstaller"] or "pending"
        lines.append(f"  - [{target}]({repo}/{manifest['path']}) required minimum `{minimum}`, "
                     f"tested installer `{tested}`.")
    return lines


def summary_for(snapshot, report):
    status = {
        "baseline": "Recorded a baseline. No previous snapshot was available.",
        "unchanged": "No changes since the previous snapshot.",
        "changed": "Upstream metadata changed.",
    }[report["status"]]
    lines = ["# Upstream update report", "", status, "",
             f"Observed at `{snapshot['observedAtUtc']}`.", ""]
    for key, component in snapshot["components"].items():
        lines.extend(component_summary(component, snapshot["sources"][key]))
    if report["changes"]:
        lines.extend(("", "## Changes", ""))
        for change in report["changes"]:
            before = html.escape(json.dumps(change["before"], ensure_ascii=True))
            after = html.escape(json.dumps(change["after"], ensure_ascii=True))
            field = html.escape(change["field"])
            lines.append(f"- <code>{field}</code> changed from <code>{before}</code> to <code>{after}</code>.")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--previous", type=Path, help="Previous snapshot for comparison")
    args = parser.parse_args(argv)
    try:
        previous = read_snapshot(args.previous) if args.previous else None
        current = make_snapshot()
        report = compare_snapshots(previous, current)
        summary = summary_for(current, report)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for name, value in (("snapshot.json", current), ("changes.json", report)):
            (args.output_dir / name).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        (args.output_dir / "summary.md").write_text(summary, encoding="utf-8")
        print(summary.rstrip())
    except HTTPError as error:
        print(f"Upstream update collection failed at {error.url}: {error}", file=sys.stderr)
        return 1
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"Upstream update collection failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

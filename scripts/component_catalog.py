"""Read GISInternals component configuration and public version metadata."""

import base64
import json
from pathlib import Path
import re


CATALOG = Path(__file__).resolve().parents[1] / "catalog"
GITHUB_HOSTS = frozenset({"api.github.com"})
GIT_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}")


def _check_path(path):
    if not re.fullmatch(r"(?:[a-zA-Z0-9_-]+/)*[a-zA-Z0-9_.-]+\.json", path):
        raise ValueError(f"Expected a repository-relative JSON path, got {path!r}.")


def _check_entry(entry):
    if entry["schemaVersion"] != 1 or not re.fullmatch(r"gisinternals/[a-zA-Z0-9_.-]+", entry["repository"]):
        raise ValueError("Expected a version 1 GISInternals component.")
    if not re.fullmatch(r"[a-z][a-z0-9-]*", entry["sourceKey"]):
        raise ValueError("Invalid source key.")
    if not isinstance(entry["dependsOn"], list):
        raise ValueError("Expected a list of component dependencies.")
    if entry["monitor"] == "github-release":
        if not re.fullmatch(r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_.-]+", entry["upstream"]):
            raise ValueError("Invalid upstream repository.")
        _check_path(entry["sourceLock"])
    elif entry["monitor"] == "microsoft-vc14":
        if set(entry["channels"]) != {"vs2022Current", "vsStable"}:
            raise ValueError("Both Visual Studio channels are required.")
        if set(entry["manifests"]) != {"win-x86", "win-x64"} or set(entry["installerLinks"]) != set(entry["manifests"]):
            raise ValueError("Both VC14 targets require manifests and installer links.")
        for path in entry["manifests"].values():
            _check_path(path)
        for url in entry["channels"].values():
            if not re.fullmatch(r"https://aka\.ms/vs/([0-9]+/release|stable)/channel", url):
                raise ValueError("Expected an official Microsoft channel URL.")
        for target, url in entry["installerLinks"].items():
            if url != f"https://aka.ms/vc14/vc_redist.{target.removeprefix('win-')}.exe":
                raise ValueError(f"Unexpected installer link for {target}.")
    else:
        raise ValueError(f"Unknown monitor {entry['monitor']!r}.")


def load_catalog(directory=CATALOG):
    entries = {}
    source_keys = set()
    for path in sorted(directory.glob("*.json")):
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            _check_entry(entry)
            if not re.fullmatch(r"[a-z][a-z0-9-]*", path.stem) or entry["sourceKey"] in source_keys:
                raise ValueError("Invalid component ID or duplicate source key.")
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise ValueError(f"Invalid catalog entry {path.name}: {error}") from error
        source_keys.add(entry["sourceKey"])
        entries[path.stem] = entry
    if not entries:
        raise ValueError(f"No component catalog found in {directory}.")
    for name, entry in entries.items():
        for dependency in entry["dependsOn"]:
            if dependency == name or dependency not in entries:
                raise ValueError(f"Invalid dependency {dependency!r} in {name}.")
    return entries


def read_component_file(repository, path, get_json):
    url = f"https://api.github.com/repos/{repository}/contents/{path}?ref=main"
    payload, _ = get_json(url, GITHUB_HOSTS)
    if payload["type"] != "file" or payload["encoding"] != "base64" or payload["path"] != path:
        raise ValueError(f"Invalid GitHub file response for {repository}/{path}.")
    return json.loads(base64.b64decode("".join(payload["content"].split()), validate=True))


def release_comparison(entry, release, get_json):
    lock = read_component_file(entry["repository"], entry["sourceLock"], get_json)
    version = lock["version"]
    if (lock["schemaVersion"] != 1 or lock["repository"] != f"https://github.com/{entry['upstream']}.git"
            or not VERSION.fullmatch(version) or lock["tag"] != f"v{version}"
            or not GIT_SHA.fullmatch(lock["commit"])):
        raise ValueError(f"Invalid source lock for {entry['repository']}.")

    def numeric_version(value):
        parts = [int(part) for part in value.split(".")]
        return parts + [0] * (4 - len(parts))

    current = numeric_version(version)
    latest = numeric_version(release["tag"].removeprefix("v"))
    if current < latest:
        status = "update-available"
    elif current > latest:
        status = "ahead"
    elif lock["tag"] != release["tag"]:
        status = "tag-mismatch"
    elif lock["commit"] != release["commit"]:
        status = "commit-mismatch"
    else:
        status = "current"
    return {
        "sourceLock": {"path": entry["sourceLock"], "tag": lock["tag"], "commit": lock["commit"]},
        "comparison": status,
    }


def runtime_versions(entry, get_json):
    versions = {}
    for target, path in entry["manifests"].items():
        manifest = read_component_file(entry["repository"], path, get_json)
        if (manifest["schemaVersion"] != 1 or manifest["target"] != target
                or manifest["testFixture"] is not False):
            raise ValueError(f"Expected a production runtime manifest for {target}.")
        versions[target] = {"path": path}
        for key in ("requiredMinimum", "testedInstaller"):
            record = manifest[key]
            version = None if record is None else record["version"]
            if record is not None and not VERSION.fullmatch(version):
                raise ValueError(f"Invalid {key} version for {target}.")
            versions[target][key] = version
    return {"manifests": versions}

#!/usr/bin/env python3
"""Open one central review issue for each changed upstream item."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


REPOSITORY = "gisinternals/gisinternals-automation"
ISSUES_API = f"repos/{REPOSITORY}/issues"


def existing_markers():
    result = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", f"{ISSUES_API}?state=all&per_page=100"],
        text=True, capture_output=True, check=True,
    )
    return {
        (issue.get("body") or "").partition("\n")[0].strip()
        for page in json.loads(result.stdout)
        for issue in page
        if "pull_request" not in issue and (issue.get("user") or {}).get("login") == "github-actions[bot]"
    }


def change_groups(changes):
    groups = {}
    for change in changes:
        field = change["field"]
        if len(field) > 200 or not re.fullmatch(r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)+", field):
            raise ValueError("Invalid change field.")
        parts = field.split(".")
        # A release, a Visual Studio channel and each installer target are separate reviews.
        if parts[1] in ("visualStudioChannels", "redistributableLinks"):
            if len(parts) < 3:
                raise ValueError("Missing Microsoft channel or installer target.")
            key = tuple(parts[:3])
        else:
            key = (parts[0],)
        groups.setdefault(key, []).append(change)
    return groups


def display_value(value):
    # Keep upstream strings on one line and inside a Markdown code span.
    rendered = json.dumps(value, sort_keys=True)
    if isinstance(value, str) and value:
        rendered = rendered[1:-1]
    rendered = rendered.replace("`", r"\u0060").replace("@", r"\u0040")
    if len(rendered) > 400:
        rendered = rendered[:400] + "..."
    return f"`{rendered}`"


def review_issue(snapshot, key, changes, run_id):
    component = snapshot["components"][key[0]]
    repository = component["repository"]
    if not re.fullmatch(r"gisinternals/[a-zA-Z0-9_-]+", repository):
        raise ValueError("Invalid component repository.")
    if len(key) == 1:
        subject = f"{key[0]} release"
        tag = snapshot["sources"][key[0]]["tag"]
        if re.fullmatch(r"[a-zA-Z0-9._+-]{1,60}", tag):
            subject += f" {tag}"
    elif key[1] == "visualStudioChannels":
        channel = {"vsStable": "Stable", "vs2022Current": "2022 Current"}.get(key[2], key[2])
        subject = f"Visual Studio {channel} channel"
    else:
        subject = f"VC14 installer metadata for {key[2]}"

    # Exclude run IDs and observation times so that a partial retry reuses each issue.
    ordered = sorted(changes, key=lambda change: change["field"])
    digest = hashlib.sha256(json.dumps(ordered, sort_keys=True).encode("utf-8")).hexdigest()
    marker = f"<!-- gisinternals-upstream-v1:{digest} -->"
    lines = [
        marker, "",
        f"Review the upstream changes for [{repository}](https://github.com/{repository}) "
        "and decide whether the component needs an update.",
    ]
    if component["dependents"]:
        dependents = ", ".join(display_value(name) for name in component["dependents"])
        lines.append(f"Check the impact on {dependents}.")
    lines.extend(["", "## Changes", ""])
    for change in ordered[:20]:
        before = display_value(change["before"])
        after = display_value(change["after"])
        lines.append(f"- `{change['field']}` changed from {before} to {after}.")
    if len(ordered) > 20:
        lines.append("- See the monitoring report for the remaining fields.")
    lines.extend(["", f"[Monitoring report](https://github.com/{REPOSITORY}/actions/runs/{run_id})"])
    return marker, {"title": f"Review {subject}", "body": "\n".join(lines)}


def publish(report_dir):
    report = json.loads((report_dir / "changes.json").read_text(encoding="utf-8"))
    if report["schemaVersion"] != 1:
        raise ValueError("Unsupported changes report.")
    if report["status"] in ("baseline", "unchanged"):
        return
    if report["status"] != "changed" or not report["changes"]:
        raise ValueError("Invalid change status or missing changes.")

    run_id = os.environ["GITHUB_RUN_ID"]
    if os.environ["GITHUB_REPOSITORY"] != REPOSITORY or not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("Expected a run in the central automation repository.")
    snapshot = json.loads((report_dir / "snapshot.json").read_text(encoding="utf-8"))
    if snapshot["schemaVersion"] != 1 or snapshot["observedAtUtc"] != report["observedAtUtc"]:
        raise ValueError("Snapshot and changes report do not match.")

    groups = change_groups(report["changes"])
    issues = [review_issue(snapshot, key, changes, run_id) for key, changes in groups.items()]
    markers = existing_markers()
    for marker, issue in issues:
        if marker in markers:
            print("A review issue already exists for this change.")
            continue
        result = subprocess.run(
            ["gh", "api", "--method", "POST", ISSUES_API, "--input", "-"],
            input=json.dumps(issue), text=True, capture_output=True, check=True,
        )
        print(f"Created review issue #{int(json.loads(result.stdout)['number'])}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        publish(args.report_dir)
    except subprocess.CalledProcessError as error:
        print(f"GitHub issue request failed with exit code {error.returncode}.", file=sys.stderr)
        return 1
    except (OSError, KeyError, TypeError, ValueError):
        print("Check the monitoring report and GitHub workflow environment.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

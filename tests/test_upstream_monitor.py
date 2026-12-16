"""Offline tests for the upstream metadata monitor."""

import base64
import copy
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.request import Request


scripts = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(scripts))
try:
    import component_catalog as catalog
    spec = importlib.util.spec_from_file_location("upstream_monitor", scripts / "Watch-UpstreamUpdates.py")
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
finally:
    sys.path.remove(str(scripts))


def fixture_snapshot():
    return {
        "schemaVersion": 1,
        "observedAtUtc": "2025-01-01T00:00:00Z",
        "components": {
            "zlib": {
                "id": "zlib",
                "repository": "gisinternals/gisinternals-zlib",
                "sourceLock": {"tag": "v9.1", "commit": "a" * 40, "path": "zlib-source.json"},
                "comparison": "current",
                "dependents": [],
            },
            "microsoft": {
                "id": "msvc-runtime",
                "repository": "gisinternals/gisinternals-msvc-runtime",
                "manifests": {"win-x86": {"path": "x86.json", "requiredMinimum": None, "testedInstaller": None}},
                "dependents": ["zlib"],
            },
        },
        "sources": {
            "zlib": {
                "tag": "v9.1",
                "commit": "a" * 40,
                "releaseUrl": "https://github.com/madler/zlib/releases/tag/v9.1",
            },
            "microsoft": {
                "visualStudioChannels": {
                    "vs2022Current": {"productDisplayVersion": "17.99"},
                    "vsStable": {"productDisplayVersion": "18.99"},
                },
                "redistributableLinks": {"win-x86": {"etag": "fixture-old"}},
            },
        },
    }


def file_payload(path, content):
    encoded = base64.b64encode(json.dumps(content).encode()).decode()
    return {"type": "file", "encoding": "base64", "path": path, "content": encoded}


class CatalogTests(unittest.TestCase):
    def test_release_comparison_checks_version_and_commit_independently(self):
        entry = catalog.load_catalog()["zlib"]
        lock = {
            "schemaVersion": 1, "repository": "https://github.com/madler/zlib.git",
            "tag": "v9.10", "version": "9.10", "commit": "a" * 40,
        }

        def get_json(url, allowed_hosts):
            self.assertEqual(allowed_hosts, {"api.github.com"})
            self.assertEqual(url, "https://api.github.com/repos/gisinternals/gisinternals-zlib/contents/zlib-source.json?ref=main")
            return file_payload("zlib-source.json", lock), url

        cases = [
            ("v9.10", "a", "current"),
            ("v9.10", "b", "commit-mismatch"),
            ("v9.9", "b", "ahead"),
            ("v9.11", "b", "update-available"),
            ("v9.10.0", "b", "tag-mismatch"),
        ]
        for tag, letter, status in cases:
            with self.subTest(tag=tag, status=status):
                result = catalog.release_comparison(entry, {"tag": tag, "commit": letter * 40}, get_json)
                self.assertEqual(result["comparison"], status)
        lock["repository"] = "https://github.com/other/zlib.git"
        with self.assertRaisesRegex(ValueError, "Invalid source lock"):
            catalog.release_comparison(entry, {}, get_json)

    def test_manifest_values_stay_separate_and_fixtures_are_rejected(self):
        entry = catalog.load_catalog()["msvc-runtime"]
        fixture = False

        def get_json(url, allowed_hosts):
            target = "win-x86" if "win-x86" in url else "win-x64"
            manifest = {
                "schemaVersion": 1, "target": target, "testFixture": fixture,
                "requiredMinimum": None if target == "win-x86" else {"version": "14.10"},
                "testedInstaller": {"version": "14.9"},
            }
            return file_payload(entry["manifests"][target], manifest), url

        targets = catalog.runtime_versions(entry, get_json)["manifests"]
        self.assertIsNone(targets["win-x86"]["requiredMinimum"])
        self.assertEqual(targets["win-x64"]["requiredMinimum"], "14.10")
        self.assertEqual(targets["win-x64"]["testedInstaller"], "14.9")
        fixture = True
        with self.assertRaisesRegex(ValueError, "production runtime manifest"):
            catalog.runtime_versions(entry, get_json)

    def test_invalid_dependencies_and_channel_endpoints_are_rejected(self):
        entries = catalog.load_catalog()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "zlib.json").write_text(json.dumps(entries["zlib"]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid dependency"):
                catalog.load_catalog(root)
            runtime = entries["msvc-runtime"]
            runtime["channels"]["vsStable"] = runtime["installerLinks"]["win-x64"]
            (root / "msvc-runtime.json").write_text(json.dumps(runtime), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "channel URL"):
                catalog.load_catalog(root)

    def test_collection_uses_catalog_and_records_direct_dependents(self):
        with (patch.object(monitor, "collect_release") as release,
              patch.object(monitor, "collect_microsoft") as microsoft,
              patch.object(monitor, "release_comparison", return_value={}),
              patch.object(monitor, "runtime_versions", return_value={})):
            snapshot = monitor.make_snapshot()
            release.assert_called_once_with("madler/zlib", monitor.fetch_json)
            microsoft.assert_called_once_with(catalog.load_catalog()["msvc-runtime"], monitor.fetch_json, monitor.fetch_head)
            self.assertEqual(snapshot["components"]["microsoft"]["dependents"], ["zlib"])
            self.assertEqual(snapshot["components"]["zlib"]["dependents"], [])


class MonitorTests(unittest.TestCase):
    def test_baseline_and_timestamp_only_comparison(self):
        previous = fixture_snapshot()
        current = copy.deepcopy(previous)
        current["observedAtUtc"] = "2025-01-02T00:00:00Z"

        baseline = monitor.compare_snapshots(None, previous)
        self.assertEqual(baseline["status"], "baseline")
        self.assertIsNone(baseline["previousObservedAtUtc"])
        self.assertEqual(baseline["changes"], [])
        unchanged = monitor.compare_snapshots(previous, current)
        self.assertEqual(unchanged["status"], "unchanged")
        self.assertEqual(unchanged["previousObservedAtUtc"], previous["observedAtUtc"])
        self.assertEqual(unchanged["changes"], [])

    def test_changes_report_both_sources_and_escape_values(self):
        previous = fixture_snapshot()
        current = copy.deepcopy(previous)
        current["sources"]["zlib"]["commit"] = "b" * 40
        current["sources"]["microsoft"]["redistributableLinks"]["win-x86"]["etag"] = "<fixture-new>"

        report = monitor.compare_snapshots(previous, current)
        self.assertEqual(report["status"], "changed")
        self.assertEqual(report["changes"], [
            {"field": "microsoft.redistributableLinks.win-x86.etag", "before": "fixture-old", "after": "<fixture-new>"},
            {"field": "zlib.commit", "before": "a" * 40, "after": "b" * 40},
        ])
        self.assertIn("&lt;fixture-new&gt;", monitor.summary_for(current, report))

    def test_runtime_handoff_and_pin_edits_do_not_create_false_upstream_changes(self):
        current = fixture_snapshot()
        previous = copy.deepcopy(current)
        del previous["components"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(previous), encoding="utf-8")
            self.assertEqual(monitor.compare_snapshots(monitor.read_snapshot(path), current)["status"], "unchanged")
        previous = copy.deepcopy(current)
        current["components"]["zlib"]["sourceLock"]["tag"] = "v9.2"
        current["sources"]["new"] = {"tag": "v1.0"}
        self.assertEqual(monitor.compare_snapshots(previous, current)["changes"], [])

    def test_zlib_annotated_tag_resolves_to_commit(self):
        objects = {
            "/releases/latest": {"tag_name": "v9.1", "draft": False, "prerelease": False,
                                 "published_at": "2025-01-01T00:00:00Z", "body": "fixture"},
            "/git/ref/tags/v9.1": {"ref": "refs/tags/v9.1", "object": {"sha": "a" * 40, "type": "tag"}},
            "/git/tags/" + "a" * 40: {"tag": "v9.1", "object": {"sha": "b" * 40, "type": "commit"}},
        }

        def fetch_json(url, allowed_hosts):
            self.assertEqual(allowed_hosts, {"api.github.com"})
            return objects[url.removeprefix("https://api.github.com/repos/madler/zlib")], url

        self.assertEqual(monitor.collect_release("madler/zlib", fetch_json)["commit"], "b" * 40)
        objects["/releases/latest"]["prerelease"] = True
        with self.assertRaisesRegex(ValueError, "stable version tag"):
            monitor.collect_release("madler/zlib", fetch_json)

    def test_microsoft_channel_and_installer_metadata_use_distinct_requests(self):
        entry = catalog.load_catalog()["msvc-runtime"]

        catalog_url = "https://download.visualstudio.microsoft.com/example/VisualStudio.vsman"
        manifest = {"fileName": "VisualStudio.vsman", "sha256": "A" * 64, "url": catalog_url}
        channel = {
            "info": {"productDisplayVersion": "18.99", "buildVersion": "18.99.42"},
            "channelItems": [{"id": "Microsoft.VisualStudio.Manifests.VisualStudio", "type": "Manifest",
                              "version": "18.99.43", "payloads": [manifest]}],
        }

        def fetch_json(url, allowed_hosts):
            self.assertIn(url, entry["channels"].values())
            self.assertIn("download.visualstudio.microsoft.com", allowed_hosts)
            return channel, url

        def fetch_head(url, allowed_hosts):
            self.assertIn(url, entry["installerLinks"].values())
            self.assertIn("download.visualstudio.microsoft.com", allowed_hosts)
            return {"etag": "fixture", "content-length": "42"}, url

        result = monitor.collect_microsoft(entry, fetch_json, fetch_head)
        self.assertEqual(result["visualStudioChannels"]["vsStable"]["catalog"], {
            "version": "18.99.43", "url": catalog_url, "advertisedSha256": "a" * 64,
        })
        self.assertEqual(result["redistributableLinks"]["win-x86"]["contentLength"], 42)
        self.assertIsNone(result["redistributableLinks"]["win-x64"]["lastModified"])
        manifest["sha256"] = "bad digest"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            monitor.collect_microsoft(entry, fetch_json, fetch_head)

    def test_redirect_keeps_head_and_requires_an_allowed_https_host(self):
        initial = Request("https://aka.ms/example", headers={"User-Agent": "monitor test"}, method="HEAD")
        initial.add_unredirected_header("Host", "aka.ms")
        initial.add_unredirected_header("Authorization", "Bearer fixture")
        handler = monitor.MetadataRedirects({"aka.ms", "download.visualstudio.microsoft.com"})
        destination = "https://download.visualstudio.microsoft.com/example.exe"

        redirected = handler.redirect_request(initial, None, 302, "Found", {}, destination)
        self.assertEqual(redirected.full_url, destination)
        self.assertEqual(redirected.get_method(), "HEAD")
        self.assertEqual(redirected.get_header("User-agent"), "monitor test")
        self.assertFalse(redirected.has_header("Host"))
        self.assertFalse(redirected.has_header("Authorization"))
        with self.assertRaisesRegex(ValueError, "channel redirect"):
            handler.redirect_request(Request("https://aka.ms/vs/stable/channel"), None, 302, "Found", {}, destination)
        for unsafe in ("http://aka.ms/example", "https://example.com/example.exe"):
            with self.subTest(unsafe=unsafe), self.assertRaisesRegex(ValueError, "Unexpected metadata endpoint"):
                handler.redirect_request(initial, None, 302, "Found", {}, unsafe)

    def test_installer_head_does_not_read_the_response_body(self):
        url = "https://aka.ms/example"
        with patch.object(monitor, "build_opener") as build_opener:
            open_request = build_opener.return_value.open
            response = open_request.return_value.__enter__.return_value
            response.geturl.return_value = url
            response.headers = {"ETag": "fixture"}

            self.assertEqual(monitor.fetch_head(url, {"aka.ms"}), ({"etag": "fixture"}, url))
            self.assertEqual(open_request.call_args.args[0].get_method(), "HEAD")
            response.read.assert_not_called()

    def test_api_token_goes_only_to_the_github_api(self):
        cases = (("api.github.com", "Bearer fixture"), ("aka.ms", None))
        with patch.dict(os.environ, {"UPSTREAM_GITHUB_TOKEN": "fixture"}):
            for host, expected in cases:
                with self.subTest(host=host), patch.object(monitor, "build_opener") as build_opener:
                    url = f"https://{host}/example"
                    open_request = build_opener.return_value.open
                    response = open_request.return_value.__enter__.return_value
                    response.geturl.return_value = url
                    response.read.return_value = b"{}"

                    monitor.fetch_json(url, {host})
                    self.assertEqual(open_request.call_args.args[0].get_header("Authorization"), expected)

    def test_cli_writes_three_reports_and_fails_on_unusable_evidence(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            output = root / "report"
            with patch.object(monitor, "make_snapshot", return_value=fixture_snapshot()), patch("sys.stdout"):
                self.assertEqual(monitor.main(["--output-dir", str(output)]), 0)
            self.assertEqual({path.name for path in output.iterdir()}, {"changes.json", "snapshot.json", "summary.md"})
            self.assertEqual(json.loads((output / "changes.json").read_text())["status"], "baseline")

            bad_snapshot = root / "invalid.json"
            bad_snapshot.write_text('{"schemaVersion": 2}', encoding="utf-8")
            failed_output = root / "failed"
            with patch("sys.stderr"), patch.object(monitor, "make_snapshot") as collect:
                self.assertEqual(monitor.main(["--output-dir", str(failed_output), "--previous", str(bad_snapshot)]), 1)
                collect.assert_not_called()
            with patch("sys.stderr"), patch.object(monitor, "make_snapshot", side_effect=OSError("offline fixture")):
                self.assertEqual(monitor.main(["--output-dir", str(failed_output)]), 1)
            self.assertFalse(failed_output.exists())


if __name__ == "__main__":
    unittest.main()

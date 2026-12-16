"""Exercise the publisher without making GitHub requests."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


script = Path(__file__).resolve().parents[1] / "scripts" / "Publish-UpstreamIssues.py"
spec = importlib.util.spec_from_file_location("upstream_issues", script)
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


def response(payload):
    return subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(payload))


class PublisherTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.snapshot = {
            "schemaVersion": 1,
            "observedAtUtc": "2025-01-02T00:00:00Z",
            "components": {
                "zlib": {"repository": "gisinternals/gisinternals-zlib", "dependents": []},
                "microsoft": {"repository": "gisinternals/gisinternals-msvc-runtime", "dependents": ["zlib"]},
            },
            "sources": {"zlib": {"tag": "v9.2"}},
        }
        self.report = {
            "schemaVersion": 1,
            "observedAtUtc": self.snapshot["observedAtUtc"],
            "status": "changed",
            "changes": [
                {"field": "zlib.tag", "before": "v9.1", "after": "v9.2"},
                {"field": "zlib.commit", "before": "a" * 40, "after": "b" * 40},
                {"field": "microsoft.visualStudioChannels.vsStable.buildVersion", "before": "1", "after": "2"},
                {"field": "microsoft.redistributableLinks.win-x86.etag", "before": "old", "after": "new"},
                {"field": "microsoft.redistributableLinks.win-x64.etag", "before": "old", "after": "new"},
            ],
        }
        environment = patch.dict(os.environ, GITHUB_REPOSITORY=publisher.REPOSITORY, GITHUB_RUN_ID="42")
        environment.start()
        self.addCleanup(environment.stop)
        requests = patch.object(publisher.subprocess, "run")
        self.gh = requests.start()
        self.addCleanup(requests.stop)

    def run_publisher(self):
        (self.root / "snapshot.json").write_text(json.dumps(self.snapshot), encoding="utf-8")
        (self.root / "changes.json").write_text(json.dumps(self.report), encoding="utf-8")
        with patch("sys.stdout"), patch("sys.stderr"):
            return publisher.main(["--report-dir", str(self.root)])

    def test_baseline_and_unchanged_do_not_contact_github(self):
        for status in ("baseline", "unchanged"):
            self.report.update(status=status, changes=[])
            self.assertEqual(self.run_publisher(), 0)
        self.gh.assert_not_called()

    def test_group_by_release_channel_and_installer_target(self):
        self.gh.side_effect = [response([[]])] + [response({"number": number}) for number in range(1, 5)]
        self.assertEqual(self.run_publisher(), 0)
        listing, *posts = self.gh.call_args_list
        self.assertIn("--paginate", listing.args[0])
        self.assertIn("state=all", listing.args[0][-1])
        self.assertEqual(len(posts), 4)
        for post in posts:
            self.assertEqual(post.args[0], ["gh", "api", "--method", "POST", publisher.ISSUES_API, "--input", "-"])
        issues = [json.loads(post.kwargs["input"]) for post in posts]
        self.assertIn("v9.2", issues[0]["title"])
        self.assertIn("zlib.tag", issues[0]["body"])
        self.assertIn("zlib.commit", issues[0]["body"])
        self.assertIn("gisinternals/gisinternals-zlib", issues[0]["body"])
        self.assertIn("zlib", issues[1]["body"])
        self.assertIn("actions/runs/42", issues[1]["body"])
        self.assertIn("win-x86", issues[2]["title"])
        self.assertIn("win-x64", issues[3]["title"])

    def test_retry_after_partial_failure_skips_closed_issue_and_ignores_pull_requests(self):
        self.report["changes"] = self.report["changes"][:3]
        self.gh.side_effect = [response([[]]), response({"number": 1}), subprocess.CalledProcessError(1, "gh")]
        self.assertEqual(self.run_publisher(), 1)
        first, second = [json.loads(post.kwargs["input"]) for post in self.gh.call_args_list[1:]]
        bot = {"login": "github-actions[bot]"}
        pages = [
            [{"user": bot, "body": second["body"], "pull_request": {}}],
            [{"user": bot, "body": first["body"], "state": "closed"}],
        ]
        self.gh.reset_mock()
        self.gh.side_effect = [response(pages), response({"number": 2})]
        self.report["changes"].reverse()
        os.environ["GITHUB_RUN_ID"] = "43"
        self.assertEqual(self.run_publisher(), 0)
        self.assertEqual(self.gh.call_count, 2)
        retry = json.loads(self.gh.call_args.kwargs["input"])
        self.assertEqual(retry["title"], second["title"])
        self.assertIn("actions/runs/43", retry["body"])

    def test_untrusted_values_stay_in_code_spans(self):
        self.report["changes"] = self.report["changes"][-1:]
        self.report["changes"][0]["after"] = "`\n::warning::@example" + "x" * 5000
        self.gh.side_effect = [response([[]]), response({"number": 3})]
        self.assertEqual(self.run_publisher(), 0)
        issue = json.loads(self.gh.call_args.kwargs["input"])
        self.assertNotIn("\n::warning::", issue["body"])
        self.assertNotIn("@example", issue["body"])
        self.assertIn(r"\u0060", issue["body"])
        self.assertLess(len(issue["body"]), 1200)

    def test_foreign_repository_or_mismatched_reports_fail_before_writing(self):
        with patch.dict(os.environ, GITHUB_REPOSITORY="other/repository"):
            self.assertEqual(self.run_publisher(), 1)
        self.report["observedAtUtc"] = "2024-12-01T00:00:00Z"
        self.assertEqual(self.run_publisher(), 1)
        self.gh.assert_not_called()


if __name__ == "__main__":
    unittest.main()

# GISInternals Automation

Shared automation, upstream monitoring and release coordination for GISInternals projects.

## Daily upstream checks

[Watch upstream updates](https://github.com/gisinternals/gisinternals-automation/actions/workflows/watch-upstreams.yml) runs daily at 07:17 Europe/Budapest. To check now, select **Run workflow** on `main` and leave the initial snapshot blank. Open a run to read its summary or download `upstream-monitor-<attempt>`. GitHub retains reports for 30 days.

| Component | Upstream evidence | GISInternals metadata |
| --- | --- | --- |
| [zlib](catalog/zlib.json) | Latest stable [release](https://github.com/madler/zlib/releases/latest), resolved commit and release notes digest | [Build pin](https://github.com/gisinternals/gisinternals-zlib/blob/main/zlib-source.json) including tag and exact commit |
| [MSVC runtime](catalog/msvc-runtime.json) | [Visual Studio channels](https://learn.microsoft.com/en-us/visualstudio/install/command-line-parameter-examples#using---channeluri) and response headers for the [VC14 installer links](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist) | Required minimum and tested installer from the [x86 and x64 manifests](https://github.com/gisinternals/gisinternals-msvc-runtime/tree/main/manifests/vc14) |

The collector uses HEAD throughout installer redirects. A Visual Studio version identifies its channel. Installer headers describe the distribution endpoints. Each runtime manifest records the independently reviewed minimum and tested installer. Pending values appear as `null` in JSON.

### Reading a report

- `snapshot.json` records upstream observations in `sources` and project pins, runtime metadata and direct dependents in `components`.
- `changes.json` compares upstream fields with the most recent usable successful scheduled or manual run on the same branch. The status is `baseline`, `unchanged` or `changed`. A newly registered source starts its own history.
- `summary.md` shows the observations and the build pin comparison. A newer stable version is marked `update-available`. A different commit under the same tag is marked `commit-mismatch`.

Both JSON files use schema version 1. A collection failure fails the workflow. The next check uses the last successful observation. The optional `initial_snapshot` input accepts a previous monitor's public `snapshot.json` for the first manual run on `main`.

### Review issues

When upstream metadata changes on `main`, a separate job opens [review issues in this repository](https://github.com/gisinternals/gisinternals-automation/issues). Related fields for a release, a Visual Studio channel or an installer architecture share one issue. Each issue links to its run and lists affected projects. Retries check open and closed issues for the same change.

Collection has read access. Only the issue job receives `issues: write`. Pull requests run offline tests. Component maintainers review updates in their own repositories, where they own version pins, runtime policy, builds and releases.

## Run locally

Use Python 3.10 or later from the repository root. Tests run offline. Collection reads public metadata and writes the report to the selected directory.

```sh
python3 -m unittest discover -s tests -p 'test_*.py'
python3 scripts/Watch-UpstreamUpdates.py --output-dir artifacts/baseline
python3 scripts/Watch-UpstreamUpdates.py --previous artifacts/baseline/snapshot.json --output-dir artifacts/current
```

The collector exits with `0` after writing a report and `1` on collection or comparison failure. If anonymous requests reach the GitHub API rate limit, supply a read token in `UPSTREAM_GITHUB_TOKEN`.

## Component catalog

Each JSON filename in [catalog](catalog/) supplies a component ID. Use a unique, stable `sourceKey` for its observation history. List direct dependencies by ID in `dependsOn`. The zlib Windows build uses the shared VC14 runtime, so the monitor includes zlib in runtime reviews.

For another GitHub project with numeric `v` tags and the same source lock format, copy [zlib.json](catalog/zlib.json) and set the repository, dependencies, source key, upstream and lock path. Paths refer to `main` in the component repository. The `microsoft-vc14` monitor reads the two official channels and installer links from [msvc-runtime.json](catalog/msvc-runtime.json).

## Development

Track public work in [GitHub Issues](https://github.com/gisinternals/gisinternals-automation/issues). Maintainers use a [local CaseThread project](eng/ticketing/README.md) for implementation tasks. The automation code and documentation are covered by the [MIT license](LICENSE).

# Local development tickets

This repository uses CaseThread project `gisinternals-automation` for internal development tickets. Use GitHub Issues for public work and include the full issue URL in the corresponding CaseThread ticket.

On each development machine, set `cli` to the absolute path of the CaseThread CLI launcher and `dataRoot` to the absolute path of a private data directory in `~/.config/gisinternals/casethread.json`. The GISInternals repositories share this machine-local configuration. This repository's database is `<dataRoot>/gisinternals-automation/tickets.db`, shared across its Git worktrees. Keep the live database and its SQLite backups in private storage outside Git.

On a new machine, use Python 3 and a built CaseThread local CLI. Initialize a new database explicitly with the launcher configured in `cli`. Use the existing database when joining an active project.

```sh
"<cli>" init --db "<dataRoot>/gisinternals-automation/tickets.db" --project gisinternals-automation
```

```sh
eng/ticket list --state open
eng/ticket get --number 1
eng/ticket create --input request.json
eng/ticket capabilities
```

The wrapper uses the project key in [project.json](project.json) and returns the CaseThread CLI's JSON. Use `eng/ticket help` for the supported commands. Create snapshots with the SQLite backup API. Restore a missing database from its private backup before working on tickets.

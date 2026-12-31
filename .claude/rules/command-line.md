---
paths:
  - "private_sync/cli.py"
  - "private_sync/errors.py"
  - "private_sync/old_usage.py"
  - "private_sync/several_projects.py"
  - "private_sync/stop_signals.py"
  - "private_sync/summary_report.py"
  - "tests/test_cli.py"
  - "tests/test_crashes.py"
  - "tests/test_interrupted_checks.py"
  - "tests/test_multi_project_*.py"
---

# Command line

- `replacement_message` in `old_usage.py` runs before argparse. It recognises the version 0.1
  form and removed options, also after a subcommand, and says what replaces them. Don't
  reuse a removed option's name.
- With `--json`, `_report_as_json` prints exactly one document, whatever goes wrong.
  `_Parser.error` raises `_UsageError` so that this covers argparse too. A command returns
  a `_Report` and doesn't print, so an error can't follow half a document.
- An error that stops `preview` or `explain` is a `CodedError` from `errors.py`.
- `_describe` puts error messages through `without_keys` in `encryption.py`, because they may
  quote the config or `age`. A private key must never be shown, and a public one only by `keygen`.
- An uncaught exception makes Python exit with 1, which stands for work that has a problem.
  Every command goes through `_guarded`, which catches all of them and returns 2. Render a
  result with `_render`, so that an error there isn't reported as one of the work. Output that
  can't be printed never changes the exit code.
- `stop_signals` turns SIGTERM and SIGHUP into `Stopped`, a `BaseException`, so that the
  usual cleaning up happens. `create_backup` calls `before_finishing` just before the Archive
  gets its name. From then on a signal, Ctrl-C included, is only recorded in
  `StopSignals.received`, which code that goes on to more work has to check, as deleting old
  Archives does through `should_stop`.
- Python drops an exception that a signal handler raises while it finalizes an object, so
  `stop_signals` collects garbage from earlier work first.
- With `--multi-project`, `work_on_each` in `several_projects.py` uses a new `stop_signals` for
  each Project and checks `received` before the next. It catches every exception, so that one
  Project can't stop the others. `prepare_target` and `find_projects` come first and check
  what affects all of them.
- A backup is counted as saved whatever happens while it is described, and only totals are
  kept of each Project, because plans can be large.
- `preview` exits with 1 when the plan has a problem, because a backup of it would.
  `explain` does so for a problem with its path, or if git fails. Warnings about size,
  databases and Rules don't change the exit code.

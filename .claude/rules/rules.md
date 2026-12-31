---
paths:
  - "private_sync/old_ignore_file.py"
  - "private_sync/rule_checks.py"
  - "private_sync/rules.py"
  - "tests/test_preview_rules.py"
  - "tests/test_rules.py"
---

# Rules

- `load_rules` reads the file in `Project.root`. `parse_rules` takes bytes from any source.
  `plan_project` accepts Rules in place of the Project's own.
- Patterns are translated from git's `wildmatch.c` and compared with bytes, including its
  quirks, such as `foo**/bar` matching `foobar`. `tests/test_rules.py` compares the result
  with `git check-ignore`. Matching is always case-sensitive, whatever `core.ignorecase` is,
  so that a plan doesn't depend on the machine.
- The last matching Rule wins, also below a directory another Rule or a built-in ignore
  matched, where git would stop. A scan enters an Ignored directory only if
  `Rules.may_include_below` says that a later Rule could put something in a Layer, or if it
  matched `never` and holds clean tracked files. Searching 100,000 ignored files for an
  unanchored Rule took 0.3 seconds.
- An `IgnoredPath` for a directory covers everything in it except the files the scan lists.
  Nothing else in it is listed, apart from nested repositories. Entering a directory because
  of a Rule must not change anything that no Rule matches.
- `FileFacts.rule` is the Rule that matches a file, even where it has no effect because the
  file is clean and tracked. Only the deciding Rule is recorded. `check_rules` in
  `rule_checks.py` compares the others with all paths, to tell a Rule that matches nothing
  from one that later Rules always override.
- A `never` Rule also silences problems with what it leaves out, such as an unreadable file. A
  nested repository that it leaves out is counted in the output and listed in
  `NOT-INCLUDED.md`, without a look at whether it has work of its own.
- `conversion_message` in `old_ignore_file.py` stops the run if the directory the Rules are
  read from has a `.private-sync-ignore` and no Rules file. With both, the run continues with
  a note. `preview --rules` looks at neither.

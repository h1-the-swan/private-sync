---
paths:
  - "private_sync/file_facts.py"
  - "private_sync/json_output.py"
  - "schemas/**"
  - "tests/json_*.py"
  - "tests/test_codes.py"
  - "tests/test_*json*.py"
---

# JSON output

- There is no `jsonschema` dependency, so tests use the small validator in
  `tests/json_schema.py`, which fails on any keyword it doesn't know. Adding a new schema keyword
  means extending that validator.
- The content is in a field named by `document`. `previews`, for several Projects, holds the
  same `preview` as the document for one. It is printed with exit code 2 if a Project failed.
  Everywhere else that code comes with an `error` document.
- Write every path, pattern and name through `portable_path`, and every message through
  `_message`. A document must not hold lone surrogates, which many JSON parsers replace. The
  manifest does hold them, in place of bytes that aren't UTF-8.
- Every list needs an order that doesn't depend on the file system, and a long one goes
  through `_cut`, which says how many are left out.
- `gitignore_rules` in `git_status.py` runs `git check-ignore` once for each Checkout, with
  all paths. `git check-ignore -v` also reports lines that bring a path back.
- `ScannedFile.modified_ns` is only for information, and is left out of comparisons.

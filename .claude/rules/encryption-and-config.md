---
paths:
  - "private_sync/config.py"
  - "private_sync/encryption.py"
  - "private_sync/user_directories.py"
  - "tests/test_config.py"
  - "tests/test_keygen.py"
---

# Encryption and config

- Only `encryption.py` knows that the tool is `age`. That includes its file suffix, the
  command in the restore instructions and what counts as a valid key.
- `age` exits with 0 even if it received only part of the input. `encrypting` compares the
  size of its output with what the file format prescribes for the number of bytes written.
- Keys reach `age` through a pipe, because arguments show up in the process list. `age`
  encrypts without a `PATH`, so it can't use a plugin.
- `age-keygen` makes post-quantum keys by default only since 1.4.0, so `-pq` is passed.
- A version that can't be read, such as `(devel)`, is accepted. `check_encryption` tries the
  key before anything is written.
- The whole config must be valid, not only the Target in use. A setting that isn't known is an
  error, so add a new one to `_SETTINGS` or `_TARGET_SETTINGS`.

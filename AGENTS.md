# myscripts

Cross-platform script launcher (Windows + Linux/WSL + macOS).

## Run scripts

Use the launcher, never exec script files directly (it sets PATH, venv, env, config, templating):

```bash
run_script <script_path> [args...]   # bin/run_script.py
```

Interactive TUI: `myscripts.py` (alias `bin/s`).

## Local data

`MY_DATA_DIR` points to `.config/` in the repo root.

## Per-script config

Sibling JSON drives behavior (window mode, cwd, env):
- `<script stem>.config.json` - e.g. `server.config.json` for `server.py`.
- `.default.config.json` - dir-level fallback.

Edit the `.config.json`, not the script body, for runtime behavior.

## Python scripts

- The main launchers use `.venv` in the repo root. Setup creates it. Named script environments use `~/.venv/<name>`.
- `run_script` detects uv projects by `uv.lock` or `[tool.uv]` in `pyproject.toml` in the script directory or its parents. `venv.name` and `conda` take precedence. Skip uv-only shell wrappers. Keep `runpy` enabled unless you need to bypass `bin/run_python.py`.
- Bare imports work because the launcher adds `libs/`, `scripts/`, `scripts/r/` to `sys.path` (and `bin/` to `PATH`, not `sys.path`). Standalone runs need `PYTHONPATH=libs:scripts:scripts/r` - `libs` alone only resolves `libs/` modules (e.g. `from _shutil import ...`), not `scripts/r/` ones (e.g. `ai.*`).
- `mypy`/`ruff`/`pytest` NOT installed (default python or `<repo>/.venv`) - install before use.

## Tests

Do not create tests unless the user explicitly asks.

Tests mirror the source path under `tests/` (e.g. `utils/dateutil.py` -> `tests/utils/test_dateutil.py`). `discover` only collects top-level `tests/*.py`; tests in subdirs are not auto-discovered, so run those by file path.

```bash
PYTHONPATH=libs:scripts:scripts/r python3 -m unittest discover -s tests -v   # top-level only
PYTHONPATH=libs:scripts:scripts/r python3 -m unittest tests.utils.test_dateutil -v   # a subdir test
```

## Projects and repositories

- Start new standalone projects and prototypes under `repos/` unless the user specifies another location.
- Clone external repositories under the ignored `repos/` directory.

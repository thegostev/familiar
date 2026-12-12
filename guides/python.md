# Python

The work copy has a `.venv` with the project's dependencies and dev extras installed.
`python`, `pytest`, `ruff` and `mypy` resolve from `.venv/bin`; do not create another venv
and do not `pip install` a package the Ticket did not ask for.

Before editing:
1. Read `pyproject.toml`: `requires-python`, dependencies, extras, and the pytest/ruff/mypy config.
2. Read `AGENTS.md` or `CLAUDE.md` for repo commands. Use them instead of guessing.

Code:
- Match the project's Python version. Type hints on every new function, built-in generics
  (`list[str]`, `dict[str, int]`, `str | None`), no `typing.List`/`Optional`.
- `pathlib.Path` for paths, never `os.path`. `dataclasses.dataclass(frozen=True)` for domain
  data; `StrEnum` for closed sets. Constants in UPPER_SNAKE_CASE at module top.
- Google-style docstrings on public functions. f-strings, not `%` or `.format`.
- Context managers for files, locks and connections. Never a bare `except:`; catch the
  narrowest exception and keep the cause (`raise X(...) from e`).
- No mutable default arguments. No module-level side effects on import.
- Imports: stdlib, third party, local - separated by one blank line; no unused imports.
- `subprocess.run([...], check=True)`, never `shell=True`. Use `argparse` for CLIs and
  `--dry-run` for anything that writes files, posts or deletes.
- async: `asyncio.TaskGroup` or `gather`; never block the loop with `time.sleep` or sync I/O.
- Tests: pytest. One behaviour per test, arrange-act-assert, `tmp_path` and `monkeypatch`,
  `@pytest.mark.parametrize` for tables. Unit tests never touch the network.
- Log with a timestamp (or the project's logger). Failures must be visible, not swallowed.
- Do not commit `.venv/`, caches, coverage files or secrets; do not edit `venv/`.

Run `run_checks` after every edit. If a check fails, read its output and fix the cause.

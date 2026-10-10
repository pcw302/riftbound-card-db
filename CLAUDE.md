# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

This is a freshly scaffolded `uv` project (`uv init --package`). There's no real functionality yet: `src/riftbound_card_db/__init__.py` contains only a placeholder `main()`, the README is empty, and there are no dependencies, tests, linter, or formatter configured. Update this file as the architecture takes shape.

## Tooling

- Python 3.12 (pinned in `.python-version`), managed with **uv**. The build backend is `uv_build`.
- src layout: the package lives in `src/riftbound_card_db/`.
- Console entry point: `riftbound-card-db` → `riftbound_card_db:main` (defined in `pyproject.toml` under `[project.scripts]`).

## Commands

```bash
uv sync                      # create/update .venv from uv.lock
uv run riftbound-card-db     # run the CLI entry point
uv add <pkg>                 # add a runtime dependency (updates pyproject.toml + uv.lock)
uv add --dev <pkg>           # add a dev dependency (e.g. pytest, ruff)
```

There's no test runner yet. If pytest gets added (`uv add --dev pytest`), run the suite with `uv run pytest` and a single test with `uv run pytest path/to/test_file.py::test_name`.

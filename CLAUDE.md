# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

This is a class project: a phone-friendly app where the user photographs several Riftbound cards. The app identifies each card and adds it to their personal collection. The course rules are in `~/CLAUDE.md`: uv only, one or two commands that run the whole workflow, loud validation with a suggested fix, reproducibility, and every decision must be explainable.

The approved design is in `README.md` § Roadmap: Streamlit web app, OpenCV card detection, and CLIP image-embedding nearest-neighbour against official card images. There's a single user for now, with a `user_id` column kept for later. **Only step 1 (the catalog pipeline) is built.**

## Commands

```bash
uv sync                                        # install
uv run riftbound-card-db update                # fetch -> validate -> build data/catalog.db
uv run riftbound-card-db update --source snapshot   # same, offline, from data/snapshot/
uv run pytest                                  # all tests (no network needed)
uv run pytest tests/test_validate.py::test_missing_field   # a single test
```

## Architecture

- `cli.py`: the argparse entry point (`riftbound_card_db.cli:main`). Commands catch `PipelineError` (`errors.py`) and print the message and suggested fix, then exit with code 1. Any new failure should raise `PipelineError(message, fix)`.
- `catalog/fetch.py` downloads from the API into `data/raw/<UTC ts>/{cards,sets,manifest}.json`.
  - Raw folders are never edited, and later stages read only from them, which is what makes builds reproducible.
  - Pages are requested with `sort=public_code` so they don't shift during paging.
  - The page size is capped at 100 by the API.
- `catalog/models.py`: pydantic models plus the `ALLOWED_*` value lists. A new set can add new values; validation then fails and names the list to extend.
- `catalog/checks.py`: `validate_raw()` collects every `Problem` (error or warning) before raising `ValidationFailed`. It also applies the documented stale-duplicate rule.
- `catalog/build.py` rebuilds `data/catalog.db` from scratch into a `.tmp` file, then uses `os.replace` so a failed build never damages the existing database.
- The planned `collection.db` (user data) must stay a **separate** file, so rebuilding the catalog can never wipe a user's collection.

## Data facts (verified against the API, 2026-10)

- There are 1,451 raw cards, giving 1,320 after de-duplication, across 8 sets.
- `classification.domain` is a list.
- `riftbound_id` is **not** unique. Only `id` is unique.
- 71 cards are `landscape` (battlefields).
- Different card records can share the same image (1,172 distinct images), so image matching can't tell those apart. The UI must let the user choose between them.
- `tests/conftest.py` has `make_card(n, **{"dotted.key": value})` and `write_raw()` for building test fixtures.

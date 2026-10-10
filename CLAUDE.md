# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

This is a class project: a phone-friendly app where the user photographs several Riftbound cards. The app identifies each card and adds it to their personal collection. The course rules are in `~/CLAUDE.md`: uv only, one or two commands that run the whole workflow, loud validation with a suggested fix, reproducibility, and every decision must be explainable.

The approved design is in `README.md` § Roadmap: Streamlit web app, OpenCV card detection, and CLIP image-embedding nearest-neighbour against official card images. There's a single user for now, with a `user_id` column kept for later. **Steps 1–2 are built:** the catalog pipeline, plus card images and the CLIP search index.

## Commands

```bash
uv sync                                        # install
uv run riftbound-card-db update                # fetch -> validate -> build catalog.db -> images -> index
uv run riftbound-card-db update --source snapshot --catalog-only   # fully offline
uv run pytest                                  # all tests (no network or model needed)
uv run mypy                                    # type-check src/ and tests/
uv run pytest tests/test_validate.py::test_missing_field   # a single test
```

## Code conventions

- **Type hints are required on every function, including tests and helpers.** The user finds hinted code much easier to read. `uv run mypy` must pass: `pyproject.toml` sets `disallow_untyped_defs`.
  - Use `JsonObject` (from `files.py`) for parsed JSON. Read project JSON files with `files.read_json_object()`, which turns a missing file, bad JSON or a missing key into a `PipelineError` instead of a traceback.
  - Use `Path` for file paths.
  - Use `X | None` rather than `Optional`.
  - Use Python 3.12 generics (`def f[M: BaseModel](...)`) where a function works on several model types.
  - Use a `Protocol` (e.g. `vision/embed.py::ImageEmbedder`) when tests need to swap in a fake.
- Prefer simple, explainable code. Briefly comment any non-obvious choice: the user has to be able to explain every decision.
- Tests never touch the network or the real CLIP model. Use `httpx.MockTransport` and a fake embedder (see `tests/test_index.py`).

## Architecture

- `cli.py`: the argparse entry point (`riftbound_card_db.cli:main`). Commands catch `PipelineError` (`errors.py`) and print the message and suggested fix, then exit with code 1. Any new failure should raise `PipelineError(message, fix)`.
- `catalog/fetch.py` downloads from the API into `data/raw/<UTC ts>/{cards,sets,manifest}.json`.
  - Raw folders are never edited, and later stages read only from them, which is what makes builds reproducible.
  - Pages are requested with `sort=public_code` so they don't shift during paging.
  - The page size is capped at 100 by the API.
- `catalog/models.py`: pydantic models plus the `ALLOWED_*` value lists. A new set can add new values; validation then fails and names the list to extend.
- `catalog/checks.py`: `validate_raw()` collects every `Problem` (error or warning) before raising `ValidationFailed`. It also applies the documented stale-duplicate rule.
- `catalog/build.py` rebuilds `data/catalog.db` from scratch into a `.tmp` file, then uses `os.replace` so a failed build never damages the existing database.
- `catalog/images.py` downloads each distinct image once into `data/images/<hash>.jpg`.
  - The file name is the CDN path's content hash, with the query string dropped.
  - Images are shrunk to fit 520 px and saved as JPEG. Files that already exist are skipped, so an interrupted download resumes.
- `vision/embed.py`: `Embedder` wraps CLIP ViT-B-32 (`laion2b_s34b_b79k`, CPU-only torch via the `pytorch-cpu` uv index). Images are padded to a square before CLIP's center-crop.
- `vision/index.py` stores the index in `data/index/`:
  - `embeddings.npy` (n×512, unit rows), `entries.json` (image to `card_ids`) and `manifest.json` (model, `catalog_sha256`, checksum).
  - `build_index()` reuses vectors for images it has already seen.
  - `load_index()` refuses an index that is stale, damaged or from another model.
  - `Index.nearest()` performs the cosine-similarity search.
- The planned `collection.db` (user data) must stay a **separate** file, so rebuilding the catalog can never wipe a user's collection.

## Data facts (verified against the API, 2026-10)

- There are 1,451 raw cards, giving 1,320 after de-duplication, across 8 sets.
- `classification.domain` is a list.
- `riftbound_id` is **not** unique. Only `id` is unique.
- 71 cards are `landscape` (battlefields).
- Different card records can share the same image (1,172 distinct images), so image matching can't tell those apart. The UI must let the user choose between them.
- `tests/conftest.py` has `make_card(n, **{"dotted.key": value})` and `write_raw()` for building test fixtures.

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

This is a class project: a phone-friendly app where the user photographs several Riftbound cards. The app identifies each card and adds it to their personal collection. The course rules are in `~/CLAUDE.md`: uv only, one or two commands that run the whole workflow, loud validation with a suggested fix, reproducibility, and every decision must be explainable.

The approved design is in `README.md` § Roadmap: Streamlit web app, OpenCV card detection, and CLIP image-embedding nearest-neighbour against official card images. **Steps 1–5 are built, plus an AI card detector (YOLO11n-OBB) that replaced classic OpenCV detection after the first real photo:** the catalog pipeline, card images and the CLIP search index, identification, multi-card detection, synthetic benchmarks, and the collection database with the `scan` command.

**Product requirement: multiple users who can see each other's collections with permission.** Only one local user exists so far, but every design choice must keep this possible. Collections and scans belong to a `user_id`, and every collection read or write goes through `collection/db.py` permission checks (`can_view` / `can_edit` via `collection_shares`). Never query `collection_entries` directly from the CLI or app.

## Commands

```bash
uv sync                                        # install
uv run riftbound-card-db update                # fetch -> validate -> build catalog.db -> images -> index
uv run riftbound-card-db update --source snapshot --catalog-only   # fully offline
uv run pytest                                  # all tests (no network or model needed)
uv run mypy                                    # type-check src/ and tests/
uv run riftbound-card-db evaluate              # accuracy benchmark (~1.5 min, needs the index)
uv run riftbound-card-db identify PHOTO         # test recognition on a photo; saves nothing
uv run riftbound-card-db scan PHOTO [--auto]    # detect + identify + review + add to collection
uv run riftbound-card-db remove NAME_OR_ID      # remove copies of a card from a collection
uv run riftbound-card-db collection             # list a collection (--user/--owner for other users)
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
- Tests never touch the network or the real CLIP model. Use `httpx.MockTransport` and the fakes in `tests/conftest.py`. Multi-user commands are tested end to end through `cli.main` in `tests/test_cli.py`.
- Paths come from `paths.py` (`PROJECT_ROOT`, `DATA_DIR`, `MODELS_DIR`), worked out from the code's location. Never use paths relative to the current folder: commands must work from any directory.
- `cli.py` imports PyTorch, CLIP and Ultralytics code **inside** the commands that need them, which keeps simple commands at about 0.4 s instead of 4 s. Keep heavy imports out of the top of `cli.py` and `embed.py`.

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
  - `Index.nearest()` performs the cosine-similarity search. Pass `landscape=True/False` to restrict it to one card shape.
  - Each entry has a `landscape` flag taken from the catalog's `orientation`.
- `vision/identify.py`: `identify(crops, index, embedder)` handles rotation.
  - It first stands each crop upright, then embeds it at 0/90/180/270°. The 0/180° views are searched among portrait cards and the 90/270° views among landscape cards, and the best score wins.
  - `CONFIRM_BELOW = 0.80` sets when a match is flagged for confirmation.
- **Two detectors share the `CardDetector` protocol** (`name` plus `detect(photo) -> list[Detection]`). Callers (`scan_photo`, `run_scene_benchmark`) take a detector argument, and the CLI's `make_detector` picks one (`--detector ai|classic`, default `ai`).
- `vision/ai_detect.py`: `AIDetector` runs the trained YOLO11n-OBB model (`models/card_detector.pt`, committed, about 5.6 MB) with confidence ≥ 0.5 at 640 px, then reuses `order_corners`/`flatten`/`reading_order` from `detect.py`. If the weights are missing, it raises a `PipelineError`.
- `vision/train_detector.py`, run with `cli train-detector`:
  - `write_dataset` renders `simulate_realistic_scene` photos and YOLO-OBB labels into `data/detector_dataset/`.
  - `train` fine-tunes the pretrained `models/yolo11n-obb.pt` (downloaded, gitignored) and returns the new `best.pt`.
  - **It never replaces the committed model by itself:** `install_detector` does that, only with `train-detector --install`.
  - `vision/telemetry.py::disable_ultralytics_telemetry()` runs before any YOLO use (training and `AIDetector`). It turns off both the saved `sync` setting and the switch inside the running library, because Ultralytics decides this at import time.
  - Defaults: 1,200 + 200 photos, 30 epochs, seed 0, about 2 hours on CPU.
  - `ultralytics` is AGPL-3.0.
  - `pyproject.toml` overrides `opencv-python` away, so only `opencv-python-headless` provides `cv2`. If `cv2` ever disappears, run `uv sync --reinstall-package opencv-python-headless`.
- `vision/detect.py` holds the classic OpenCV detector (`ClassicDetector`), used for comparison and as a fallback: `detect_cards(photo) -> list[Detection]`, each with an upright `crop` and its `corners` in the photo.
  - Candidates come from two sources: a Canny edge map and a table-colour difference map (Lab colour space, Otsu threshold).
  - Each candidate must have 4 corners (convex hull, then `approxPolyDP`), each corner within 90° ± 25°, and the card ratio of 0.72 ± 0.18.
  - `keep_outermost` drops any candidate whose centre lies inside a bigger one.
  - `OUTPUT_SIZE` (372×520) lives here.
- `vision/synthetic.py`:
  - `simulate_realistic_scene(cards, rng) -> (photo, corners, kept)` makes realistic photos (playmats, wood, clutter, touching or slightly overlapping cards, rounded corners). It's used both for training the AI detector and for the whole-photo benchmark (`BENCHMARK_SEED_OFFSET` keeps benchmark photos different from training ones). **Never reorder its rng calls:** that silently changes the training data and the benchmark.
  - `simulate_photo(card, rng)` makes a seeded single-card crop.
  - `simulate_scene(cards, rng, light_table)` makes a 1600×1200 photo with up to 6 cards placed in a 3×2 grid so they never overlap, and returns the true corners.
- `vision/evaluate.py` and `cli evaluate`: two benchmarks.
  - **Single cards:** exact-printing top-1/top-3, same-name top-1, time per card, and a threshold table.
  - **Whole photos:** detection recall (IoU ≥ 0.7 with the true outline), false detections, and found-and-identified share. Light and dark tables are reported separately.
  - Check changes on several seeds, since one seed of 40 photos varies by about ±2 percentage points. Results are saved in `data/benchmarks/` (gitignored). **Re-run it after any change to the model, preprocessing or `identify` logic.**
- `catalog/lookup.py`: `card_details(ids)` and `search_by_name(text)`, plus a `CardInfo` with a `.label()` for display.
- `collection/db.py`: `data/collection.db`, which holds user data. It must stay a **separate** file from `catalog.db` and is never rebuilt.
  - Tables: `users`, `collection_entries` (user, card, quantity), `collection_shares` (owner, viewer, `view`/`edit`), `scans` and `scan_cards` (the prediction and the user's choice, per detected card).
  - `connect()` sets `PRAGMA foreign_keys=ON`, applies `MIGRATIONS` according to `PRAGMA user_version`, and creates the default user `me`.
  - **To change the schema, append an SQL string to `MIGRATIONS`. Never edit an existing step (`SCHEMA_V1`, `SCHEMA_V2` …), because existing databases already ran it.** The current version is 2, which added `scans.scanned_by`.
  - `add_cards(..., catalog_db)` and `save_scan(..., catalog_db)` check card ids against the catalog with `check_card_ids`. `_add_cards_sql` is internal: it checks nothing, so only use it inside an already-checked transaction.
  - `remove_card` refuses a count below 1.
  - Card ids refer to `catalog.db`, which can't be enforced with a foreign key across two files. They're valid because they come from the catalog, and `collection` reports any id that's no longer in it.
- `collection/scan.py`: `load_photo` (JPG, PNG or HEIC, with EXIF rotation applied) → `scan_photo` → `review_interactively` / `review_automatically` → `save_reviewed_scan`.
  - Saving stores the photo once (named by its sha256) and writes the scan and the chosen cards in one transaction.
  - The review functions take `ask`/`show`/`search` callables, so the web app can reuse them and tests can fake them.

## Data facts (verified against the API, 2026-10)

- There are 1,451 raw cards, giving 1,320 after de-duplication, across 8 sets.
- `classification.domain` is a list.
- `riftbound_id` is **not** unique. Only `id` is unique.
- 71 cards are `landscape` (battlefields).
- The last benchmark (seed 0, 300 photos) gave 96.3% top-1, 98.7% top-3 and 98.3% same-name. Most misses are the right card in another printing (Signature vs Overnumbered share the same art). "Nasus, Ascended" attracts several wrong matches, a known CLIP weakness; if accuracy needs to improve, try DINOv2 embeddings.
- Detection: about 95% recall over seeds 0–2. Most misses are borderless full-art cards with soft edges on a similar-coloured table. Table difference was first limited to light tables, but once the corner-angle check existed it helped on every table, so that rule was removed.
- Different card records can share the same image (1,172 distinct images), so image matching can't tell those apart. The UI must let the user choose between them.
- `tests/conftest.py` has:
  - `make_card(n, **{"dotted.key": value})` and `write_raw()` for catalog fixtures, plus the `small_catalog_db` fixture (cards c1–c4);
  - `fake_card` / `card_like_fake` for generated card images (the trained detector needs the card-like fakes);
  - `rectangle`, and `HalvesEmbedder` (a fake embedder that notices rotation).
- **Catalog safety:** an empty download is a validation error, and `build_db` refuses a catalog more than 10% smaller than the current one unless given `--allow-shrink`.

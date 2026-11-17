# CLAUDE.md

Guidance for anyone working on this code: a person, or an AI coding assistant of any kind (Claude Code reads this file automatically; with ChatGPT/Codex or another LLM, upload or paste it at the start of a session). It is written to stand on its own: everything an assistant needs to make progress is here or in a file it names. Last checked against the code on **2026-11-17** (430 tests pass, `mypy` clean).

## What this is

This is a class project, built by two people: a phone-friendly app where the user photographs several Riftbound cards. The app identifies each card and adds it to their personal collection.

**Course rules (apply to every change):**
- **uv only:** `uv sync` / `uv run` / `uv add`. No pip, conda, or `requirements.txt`.
- **One or two commands run the whole workflow** (`update`, then `scan` or `web`).
- **Loud validation with a suggested fix:** bad input or data stops with a message that says what is wrong and how to fix it (`PipelineError(message, fix)`), never a silent skip or a bare traceback.
- **Reproducibility:** raw downloads are kept untouched with checksums, randomness is seeded, builds are rebuilt from scratch.
- **Every decision must be explainable:** prefer simple code, and comment any non-obvious choice.

The design is in `README.md`, with slide diagrams of the pipelines in `docs/diagrams/` (PNG/SVG; redraw with `uv run --with cairosvg python docs/diagrams/make_diagrams.py`). The web app is FastAPI + Jinja2 templates + CSS, with no Streamlit. **The design is chosen: `docs/web-design-plan.md`, with a clickable mockup in `design/` (dark theme, `design/tokens.css` holds every colour and size, and the user likes it). Build new pages to match it.**

## Status (2026-10-28) and what's next

- **Built:** steps 1–5 (catalog pipeline, card images and the CLIP search index, identification, multi-card detection, synthetic benchmarks, the collection database with `scan`), an AI card detector (YOLO11n-OBB) that replaced classic OpenCV detection after the first real photo, identification by printed code → printed name → CLIP picture with a trained layer, and the step 6 web app: sign-in, collection page with filters, scan and review, sharing, card page, error pages, TCGplayer prices with Normal/Foil, bulk add (lists, CSVs, whole sets, undo), demo users and key cards, and the admin dashboard (`/admin`, `docs/admin-dashboard-plan.md`, built 2026-11-17: validation statistics, figures, background jobs, retraining with an install gate).
- **Not set up yet:** Google sign-in keys (no `.env` on the main machine), so the web app runs in `--no-login` test mode. Remove test mode once sign-in works (see the web section).
- **Next:** top decks (`docs/top-decks-plan.md`: planned and decided, **nothing built**; step 1 needs a TopDeck.gg API key), then step 7 (benchmark on more real photos). The README's Status line and Roadmap (steps 1–8) list the same; keep them in step with this section.
- **New set:** Radiance (RAD) went on sale 2026-10-23 and is on TCGplayer, but the Riftcodex API doesn't list it yet (checked 2026-11-17). Once it does, `uv run riftbound-card-db update` adds it; validation may stop and name an `ALLOWED_*` list in `catalog/models.py` to extend.

## Working together

- One branch, `master`, on GitHub (`pcw302/riftbound-card-db`). `git pull` before starting; run `uv run pytest` and `uv run mypy` before every commit; keep commits small, one idea each, with a message that says why.
- `data/` is gitignored and per machine: each person runs `uv sync` then `uv run riftbound-card-db update` once to build `catalog.db`, the images and the index. Collections (`data/collection.db`), real test photos (`data/real_photos/`) and `.env` are never committed.
- The committed models (`models/card_detector.pt`, `models/identify_head.npy`) are shared; only replace them with `train-detector --install` / `train-identifier --install` after `evaluate-real` shows no loss, and say so in the commit.
- When a change makes something in this file wrong, fix this file in the same commit. Both people (and their assistants) rely on it.

**Product requirement: multiple users who can see each other's collections with permission.** The web app signs people in with Google (OAuth2); the CLI picks a user with `--user`. Collections and scans belong to a `user_id`, and every collection read or write goes through `collection/db.py` permission checks (`can_view` / `can_edit` via `collection_shares`). Never query `collection_entries` directly from the CLI or app.

## Commands

```bash
uv sync                                        # install
uv run riftbound-card-db update                # fetch -> validate -> build catalog.db -> images -> index
uv run riftbound-card-db update --source snapshot --catalog-only   # fully offline
uv run riftbound-card-db fetch | validate | build | index   # the steps of update, one at a time
uv run riftbound-card-db check-sets              # ask the API if it lists sets the catalog lacks (also an admin button)
uv run pytest                                  # all tests (no network or model needed)
uv run mypy                                    # type-check src/ and tests/
uv run riftbound-card-db evaluate              # accuracy benchmark (~1.5 min, needs the index)
uv run riftbound-card-db identify PHOTO         # test recognition on a photo; saves nothing (--no-text: picture only)
uv run riftbound-card-db evaluate-real          # accuracy on labelled real photos in data/real_photos/; saves data/benchmarks/real/<time>.json
uv run riftbound-card-db evaluate-real --head H.npy --detector-weights W.pt [--out F.json]   # score a candidate model without installing it
uv run riftbound-card-db figures                # redraw the admin page's charts from saved results -> data/figures/
uv run riftbound-card-db scan PHOTO [--auto]    # detect + identify + review + add to collection
uv run riftbound-card-db remove NAME_OR_ID      # remove copies of a card from a collection (--foil for foil copies)
uv run riftbound-card-db import LIST.txt|.csv   # bulk add a list (--dry-run: preview only, --auto: exact matches only)
uv run riftbound-card-db prices                # TCGplayer prices -> data/prices.db (also run by update)
uv run riftbound-card-db collection             # list a collection (--user/--owner for other users)
uv run riftbound-card-db web                    # web app on http://localhost:8000 (needs .env: docs/google-login.md)
uv run riftbound-card-db web --no-login         # TEMPORARY test mode: no sign-in, everyone is --user (this computer only)
uv run riftbound-card-db user list | user add NAME     # users
uv run riftbound-card-db user email me you@gmail.com   # let a Google account sign in as an existing user
uv run riftbound-card-db user admin NAME [--remove]    # make a user an admin (or take it away)
uv run riftbound-card-db share VIEWER --level view|edit|none [--user OWNER]   # share a collection
uv run riftbound-card-db train-detector [--install]     # retrain the card detector (~2 h CPU)
uv run riftbound-card-db train-identifier [--install] [--with-scans]   # retrain the identification layer (~7 min); --with-scans adds confirmed real crops
uv run riftbound-card-db key-cards               # expensive cards owned (collection/key_cards.py), for deck recommendations
uv run riftbound-card-db demo-users [--remove]        # fake users (collection/demo.py) that share view/edit/none/empty with me
uv run python design/copy_images.py && uv run python -m http.server 8765 --bind 127.0.0.1 --directory design   # web design mockup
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
- Tests never touch the network or the real CLIP model. Use `httpx.MockTransport` and the fakes in `tests/conftest.py`. Web tests use `tests/web_helpers.py` (`FakeGoogle`, `make_config`, `sign_in`; the `google` fixture is in conftest). Test modules never import each other. Multi-user commands are tested end to end through `cli.main` in `tests/test_cli.py`.
- Paths come from `paths.py` (`PROJECT_ROOT`, `DATA_DIR`, `MODELS_DIR`), worked out from the code's location. Never use paths relative to the current folder: commands must work from any directory.
  - Files inside a data folder are named once, in `paths.DataPaths` (`paths.catalog_db`, `.collection_db`, `.prices_db`, `.images`, `.pending_scans` …). CLI commands are `cmd_x(args, paths)`; the web app uses `config.paths`. Never write `data_dir / "catalog.db"` by hand. Library functions still take plain `Path`s.
- The CLI (`cli/`) imports PyTorch, CLIP and Ultralytics code **inside** the commands that need them, which keeps simple commands at about 0.4 s instead of 4 s. Keep heavy imports out of the top of the `cli/` modules and `embed.py`.

## Architecture

- `cli/` package: `__init__.py` holds the parser, the `COMMANDS` table and `main` (entry point `riftbound_card_db.cli:main`); commands live in `catalog.py`, `collection.py`, `vision.py` and `web.py`; `common.py` has `acting_users` (viewer = --user, owner = --owner or --user), `make_detector` and `make_reader`. Commands are `cmd_x(args, paths)`. Commands catch `PipelineError` (`errors.py`) and print the message and suggested fix, then exit with code 1. Any new failure should raise `PipelineError(message, fix)`.
- `catalog/fetch.py` downloads from the API into `data/raw/<UTC ts>/{cards,sets,manifest}.json`.
  - `api_set_ids(client)` (one `/sets` request, no cards) backs `check-sets`, which compares it with `sets.set_id` in `catalog.db` and names new sets; `make_client()` builds the client (tests swap it). Never called on page load.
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
- **Identification order (decided with the user): printed code → printed name → CLIP picture.** It's implemented in `collection/scan.py`: `scan_photo(..., reader)` calls `identify_by_picture`, then `use_printed_text`.
  - `ScannedCard.source` is `FROM_CODE`, `FROM_NAME` or `FROM_IMAGE`; `confident` and `several_printings` are set when the card is scanned.
  - A code is always confident. A name is confident at similarity ≥ 0.9. The code is only read when the card is ≥ 500 px tall in the photo, from a 3× flatten.
- `vision/read_text.py`: `CardTextReader(matcher)` (RapidOCR with `log_level` error; the models ship with the package, so it works offline). It only reads text; `catalog/match.py::CardMatcher` says which cards the text means.
  - **Speed:** `DETECT_MIN_SIDE = 160` stops RapidOCR's text finder from enlarging every area to a 736 px short side. Before this, OCR was about 80% of scan time (about 1.1 s per card); scans became about 3× faster with the same answers (on the 2 phone photos, 9/9). Text reading is still the slowest stage, at about 0.3 s per card.
  - Model loading takes about 4 s (2.5 s of it CLIP), so the web app should load the models once at start-up.
  - **Codes** (`catalog/match.py`): `CODE_PATTERN` parses the code; zero-padding gives `riftbound_id`; the total is checked through catalog existence; a `P` marker puts promo (`opp-`/`pr-`) printings first.
  - **Names** (`cards_for_name_fragment`): `name_keys` gives the full name, the champion part and the subtitle; matching uses `difflib` ≥ 0.8; text under 6 letters must match exactly.
  - `read()` stops at the first success. Text detection on the middle band falls back to recognising fixed title strips directly.
  - Tests use a fake reader that follows the `CardReader` protocol.
- `catalog/match.py`: `CardMatcher(catalog_db)` loads the catalog's codes, names and TCGplayer ids into dictionaries once. Every lookup returns a **list** of card ids (none of these is unique: normal + promo printings share a code, printings share a name, TCGplayer 678054 is two cards).
  - `cards_for_code(text)` (a printed code with `/total`, used by OCR), `cards_for_set_number(set, number)` (a typed `OGN-202`, no total), `cards_for_name_fragment(lines)` (OCR's forgiving name match), `cards_for_full_name(text)` (exact normalised whole name, a dict lookup), `close_full_names(text)` (typos, `get_close_matches`, about 2 ms), `cards_for_tcgplayer_id(id)`.
  - `catalog_number` pads "7a" to "007a" but keeps non-numeric numbers ("t03") as printed.
  - `cards_for_printed_name(text)` / `close_printed_names(text, cutoff)` match a name without its `(Metal)`-style tag and return every printing, **best guess first** (`best_guess_first`: untagged, then non-promo (`PROMO_PREFIXES`), then newest set). Every dictionary is filled in that order.
- `collection/bulk.py` (bulk add step 1, `docs/bulk-add-plan.md`): `read_text(text)` / `read_csv(bytes) -> (lines, ignored headers)` give `Line`s (quantity, finish, name / set code + number / TCGplayer id); `match_lines(lines, matcher)` gives `Match`es with status `EXACT` (one card), `CHECK` (several printings or a close name, difflib ≥ 0.85) or `NOT_FOUND`. Order: product id → code → name → close name. Limits (5,000 lines, 1 MB, 1–999 copies) raise `PipelineError`. `Match.best_guess` is the card added unless the person picks another (`None` for close names and not found).
  - Web (step 3): `routes/bulk_add.py` (`GET/POST /add`, `GET/POST /imports/{token}`) and `web/importing.py` (`PendingImport` in `data/pending_imports/<token>/import.json` via `PendingFolders`, same pattern as scans: per-row `choice-N`/`quantity-N`/`finish-N`/`search-N`, `action=search-N|save`, unoffered choices and bad quantities ignored). Saving applies `finish_for`, calls `db.save_import` and redirects to `/collection?imported=N`. Only into your own collection for now. CLI: `import FILE` (`cli/collection.py::cmd_import`).
  - Fill in a set (step 4): `GET/POST /add/set/{set_id}` (`add_set.html`), boxes `normal-<card id>` / `foil-<card id>`; blank or 0 adds nothing, a bad box re-renders the page (400) with every value kept. No preview (each box is one exact card): `finish_for`, then `db.save_import(source='set')`. `catalog/lookup.py::all_sets` (newest first) and `cards_in_set` (collector-number order).
  - Undo (step 5): Settings → Recent imports (`db.recent_imports`, `ImportRecord.can_undo()` shows the button); `POST /undo-import/{id}` → `/settings?undone=N`.
- `vision/identify.py`: `identify(crops, index, embedder)` handles rotation.
  - It first stands each crop upright, then embeds it at 0/90/180/270°. The 0/180° views are searched among portrait cards and the 90/270° views among landscape cards, and the best score wins. Rotations with no possible match are skipped.
  - Photo vectors go through `index.project()` (the identification layer), and `Identification.vector` keeps the best one so `Index.card_scores` can rank name candidates.
  - `confirm_threshold(index)` gives `CONFIRM_BELOW = 0.80` for plain CLIP and `CONFIRM_BELOW_WITH_LAYER = 0.50` with the layer. Both were chosen from the `evaluate` threshold table. **Recalibrate them after retraining the layer.**
- `vision/train_identifier.py` (`cli train-identifier`, about 7 minutes):
  - It trains a 512×512 matrix that starts as the identity, on frozen CLIP vectors of simulated photos (half `simulate_photo`, half `simulate_tough_photo` with foil and tiny cards, both `turn_like_detector=False`).
  - The loss is cross-entropy over all official pictures (temperature 0.05), plus a stay-close-to-identity penalty.
  - 15% of cards are held out to measure new-set performance.
  - `--with-scans` also trains on confirmed real scan crops (`admin/scan_data.py::scan_split`, train half only; the held-out half is what `evaluate-real` scores). `scan_photo_vectors` repeats each crop so they make about `SCAN_SHARE` = 10% of the examples; cards missing from the index are skipped and printed; no confirmed scans raises a `PipelineError`. `TrainingReport.scan_cards` counts them.
  - It saves to `data/identifier_runs/` and only installs to `models/identify_head.npy` (committed, 1 MB) with `--install`.
  - `vision/index.py::load_head`/`project` apply it with NumPy at load time, and `Index.raw_embeddings` keeps the plain CLIP vectors.
- `vision/evaluate_real.py` (`cli evaluate-real`) scores real photos in `data/real_photos/` (gitignored) against `labels.json` names, ignoring order. `save_real_results` writes each run to `data/benchmarks/real/<UTC time>.json` (`models` from `models_used(head_path, detector_weights)`: the head/detector paths and sha256, "none"/"classic" when unused; `photos`, `scans` or null); `--head` / `--detector-weights` score a candidate file (`load_index(..., head_path)`) and a missing one is a `PipelineError` (so is `--detector-weights` with `--detector classic`). It also scores the held-out confirmed scans (picture only, `Held-out scans: right R/N`), see `admin/scan_data.py`.
- `admin/scan_data.py`: saved scans as data. `db.confirmed_scan_cards` (admin aggregate read, `ConfirmedScanCard`) -> `load_scan_crops` re-cuts each card from the stored photo with `flatten` (a missing photo is counted as skipped, not raised) -> `split_by_scan` (a scan is held out when its seeded hash falls under 20%, so the split stays stable as scans are added; whole scans only, because cards in one photo share lighting) -> `run_scan_benchmark` (picture only: crops are already cut, so no detector or OCR). **Judge identification changes on this first**, because the simulated benchmarks flatter anything trained on the simulator.
- **Two detectors share the `CardDetector` protocol** (`name` plus `detect(photo) -> list[Detection]`). Callers (`scan_photo`, `run_scene_benchmark`) take a detector argument, and the CLI's `make_detector` picks one (`--detector ai|classic`, default `ai`).
- `vision/ai_detect.py`: `AIDetector` runs the trained YOLO11n-OBB model (`models/card_detector.pt`, committed, about 5.6 MB) with confidence ≥ 0.5 at 640 px, then reuses `order_corners`/`flatten`/`reading_order` from `detect.py`. If the weights are missing, it raises a `PipelineError`.
- `vision/train_detector.py`, run with `cli train-detector`:
  - `write_dataset` renders `simulate_realistic_scene` photos and YOLO-OBB labels into `data/detector_dataset/`.
  - `train` fine-tunes the pretrained `models/yolo11n-obb.pt` (downloaded, gitignored) and returns the new `best.pt`.
  - **It never replaces the committed model by itself:** `install_detector` does that, only with `train-detector --install` or the admin page's Install (both installers and `DETECTOR_PATH` live in `admin/compare.py`, re-exported by `train_detector` / `train_identifier`; tests monkeypatch `admin.compare.HEAD_PATH` / `DETECTOR_PATH`).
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
- `catalog/lookup.py`: `card_details(ids)` and `search_by_name(text)`, plus a `CardInfo` with a `.label()` for display and `domains` (a tuple, alphabetical, from the `card_domains` table; templates read `t.card.domains`). `placeholders(n)` gives the `?,?,?` for an SQL `IN (...)` list; use it instead of building one by hand.
- `collection/db.py`: `data/collection.db`, which holds user data (schema version 6). It must stay a **separate** file from `catalog.db` and is never rebuilt.
  - Tables: `users`, `collection_entries` (user, card, quantity), `collection_shares` (owner, viewer, `view`/`edit`), `scans` and `scan_cards` (the prediction and the user's choice, per detected card).
  - `connect()` sets `PRAGMA foreign_keys=ON`, applies `MIGRATIONS` according to `PRAGMA user_version`, and creates the default user `me`.
  - **To change the schema, append an SQL string to `MIGRATIONS`. Never edit an existing step (`SCHEMA_V1`, `SCHEMA_V2` …), because existing databases already ran it.** Version 2 added `scans.scanned_by`; version 3 added `users.google_sub` and `users.email`; version 4 added `collection_entries.finish` (rebuilding the table, as the primary key changed) and `scan_cards.chosen_finish`; version 5 added `imports` and `import_cards` (bulk add); version 6 added `users.is_admin` (admin dashboard; `is_admin` / `set_admin` / `admin_names`, CLI `user admin`).
  - `add_copies(con, viewer, owner, {(card_id, finish): n}, catalog_db)` adds many copies in one transaction (one `executemany` upsert); it checks permission, every finish, every quantity ≥ 1 and the card ids (`check_card_ids`). `add_cards(ids, finish=)` is a wrapper for one copy per id. `save_scan(..., catalog_db)` does the same checks. `_add_copies_sql` is internal: it checks nothing, so only use it inside an already-checked transaction (as `save_scan` and `save_import` do).
  - Bulk add: `save_import(con, viewer, owner, copies, source, line_count, catalog_db)` adds and records in one transaction; `recent_imports` lists them; `undo_import(con, viewer, id)` removes what the import added (at most what's still there) within `UNDO_WINDOW` (a day), once. An import you can't see is `NotFound`, like a missing one.
  - `remove_card` refuses a count below 1.
  - `user_for_google_account(subject, email, email_verified)` maps a Google sign-in to a user: by `google_sub`, else claims an unlinked user with the same **verified** email (set with `user email`), else creates a user named from the email.
  - Card ids refer to `catalog.db`, which can't be enforced with a foreign key across two files. They're valid because they come from the catalog, and `collection` reports any id that's no longer in it.
- `admin/` (admin dashboard, `docs/admin-dashboard-plan.md`): `stats.py` has the pure reads behind `/admin` (`scan_stats`, `latest_json`, `data_status`, `detector_curve`); each returns `None` when nothing exists yet. `db.scan_outcomes` is the one cross-user read (aggregate, no permission check; only the admin page calls it). It must not import torch.
  - `admin/jobs.py` (jobs started from the admin page): `JOB_KINDS` maps a kind to a `JobKind(label, minutes, steps(paths, job_folder))`, fixed CLI argument lists (nothing typed in a form reaches a command); training kinds add `compare()` (`evaluate-real --out <job>/installed.json`, then with `--head`/`--detector-weights <candidate>` `--out <job>/candidate.json`). A job is `data/admin_jobs/<UTC stamp>[-N]/` (`paths.admin_jobs`) with `job.json` (`Job`, rewritten atomically under a `fcntl` lock because the web server and the runner both change it), `plan.json` (the CLI command, data folder and steps) and `log.txt`. `start_job` refuses an unknown kind or a second job (`running_job`, checked under `start.lock`), then starts the runner in its own session; a daemon thread `wait()`s for it so a killed runner doesn't stay a zombie that looks alive. `job_state`: an exit code gives `finished`/`failed`, else `running` only if `/proc/<pid>/cmdline` (Linux/WSL only; macOS and Windows are not supported for jobs) is this job's runner (`is_this_jobs_runner`: a pid reused after a reboot is not), else `stopped`; a damaged `job.json` is listed as a failed `unreadable` job instead of breaking the list. `stop_job` (under `start.lock`, so it never misses a job being started) writes `Stop requested` to the log, then sends SIGTERM to the process group (exit code 143; a refused signal is a `PipelineError`); `read_log` reads only the file's tail; `job_dir` checks ids (`JOB_ID`) and raises `NotFound`. Tests pass `cli=` (a command that sleeps) to keep a job running. `TRAINED_MODEL` maps the training kinds to `identifier`/`detector`; `candidate_file(model, paths)` is where training leaves the new model.
  - `admin/compare.py` (candidate models, no models run): `compare(job_dir) -> Comparison | None` reads the job's `installed.json` / `candidate.json` (`real_summary`) into numeric `Row`s (cards found, names right, held-out scans right when measured; each with both runs' totals). `problem` is set when the two runs measured different photos or scans (totals differ, or scans in one run only), and then `no_loss` is False; otherwise `no_loss` = candidate ≥ installed on every row. A damaged result file is a `PipelineError` (shown in the comparison area of the page, not a 500). `install_candidate(paths, job_id)` is **the install gate**, under `start.lock` so no job starts meanwhile: no job running, a training kind, state `finished`, a usable comparison with `no_loss`, `installed.json`'s `models` sha256s equal to the files in `models/` now (`check_models_in_use`; absent sha = no file), and the candidate's sha256 equal to `candidate.json`'s `models.head_sha256` / `detector_sha256`. Any miss is a `PipelineError` and `models/` is untouched. `install_file` copies to `<dest>.installing` next to the destination, hashes that copy against the measured sha256, then `os.replace`s it in (atomic); `install_head` / `install_detector` wrap it (here so the page stays torch-free). `newest_training_job` gives the job whose comparison the page shows.
  - `admin/figures.py` (`figures` command, `cli/vision.py::cmd_figures`; the Figures section of `/admin`): `FIGURES` (file name to title, the six: benchmark history, confirm threshold, scans by week, identifier before/after, detector training, candidate vs installed) and `make_figures(paths, con) -> {name: None if written else reason skipped}`, one drawer per figure that raises `Skip(reason)` when there is nothing to draw (a skipped figure's old PNG is deleted). It reads only saved results (`paths.benchmarks/*.json`, `report.json`, `results.csv`, `scan_outcomes`, `compare.newest_training_job` + `compare`; a damaged comparison is skipped with its message). Reproducible: Agg, `figsize` (8, 4.5), dpi 150, `metadata={"Software": None}`, written to `<name>.tmp` then `os.replace`d; colours are read from `web/static/tokens.css`. matplotlib is imported inside the functions, so the page (which only imports `FIGURES`) stays light. `GET /admin/figures/{name}` (`AdminUser`, name must be in `FIGURES`, else `NotFound`; a missing file says to press Redraw figures) serves the PNG from `paths.figures`, not `/static`, because figures can show scan statistics. Every job kind that produces results ends with a `figures` step.
  - `admin/runner.py` (`python -m riftbound_card_db.admin.runner <job folder>`): `os.nice(10)` (not `preexec_fn`, unsafe with the server's threads), then each step as `python -m riftbound_card_db.cli --data-dir <root> <step>` (`cli/__main__.py`), with a `$ riftbound-card-db ...` line before it in the log; stops at the first non-zero exit and writes `exit_code` and `finished_at` last. The exit code is 1 unless the steps' own codes say otherwise, so a runner error (traceback in the log) is never `finished`.
- `web/` (step 6, FastAPI + Jinja2): `app.py::create_app(config, login=None, scanner=None)` only puts the app together: it stores a frozen `deps.AppState` (config, paths, login provider, scanner) on `app.state.riftdex`, adds the session middleware and the `/static` and `/images` mounts, calls `error_pages.install_error_handlers(app)` and includes the routers.
  - `web/deps.py` holds what every page shares: the typed `State` dependency (routes read `st.paths`, `st.login`, `st.scanner`, `st.config`, never `app.state` directly), `Database`, `User`, `SignedIn`, `AdminUser` (a signed-in `User` with `is_admin`; anyone else gets the plain 404), `owner_access`, `CollectionFilters`, `SHARE_FIX`, the templates with `money`/`avatar_colour`, and `page()`.
  - `web/routes/`: one `APIRouter` per area: `auth.py` (`/`, sign-in and out, `safe_next`), `collection.py` (`/collection`, `/u/{owner}`, the card page), `scan.py` (`/scan`, `/scans/{token}`, crops, `MAX_PHOTO_BYTES`), `bulk_add.py` (`/add`, `/imports/{token}`, `/add/set/{set_id}`, `/undo-import/{id}`) `sharing.py` (`/shared`, Settings, `/share`, `/test-user`) and `admin.py` (`/admin`, admins only: status, statistics, Actions, Figures). Admin actions (all `AdminUser`, plain `def` because start/stop wait on file locks, Post/Redirect/Get, no CSRF token because the session cookie is SameSite=lax): `POST /admin/jobs` (`kind` only; nothing else from the form reaches `start_job`), `POST /admin/jobs/stop`, `POST /admin/install` (`job_id` → `compare.install_candidate`, then `st.scanner.reload()`, 303 to `/admin?installed=<kind>&loaded=1` (no `loaded` without a scanner), which reminds to commit `models/<file>`; any reload exception re-renders 500 saying it was installed but not loaded, restart the app). The Install form is hidden while a job runs. Refusals re-render `/admin` with the message (400). While a job runs the page reloads every 5 s (`{% block head %}` in `base.html`), its buttons are disabled and Stop shows; the log tail is in a `<pre>`. Exception handlers can't live on a router, which is why they're in `error_pages.py`.
  - **Sign-in is Google OAuth2 / OpenID Connect (chosen by the user)** through Authlib (`web/auth.py::GoogleLogin`, scope `openid email`). The app talks to a `LoginProvider` protocol, so tests use `FakeGoogle` in `tests/web_helpers.py`.
  - `web/config.py::load_config` reads `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `PUBLIC_URL` from `.env` (gitignored; `.env.example` is committed), with environment variables winning. `check_google_keys` refuses swapped keys, an ID not ending in `.apps.googleusercontent.com`, and whitespace; `cli web` prints the redirect URI to register. `GoogleLogin.explain` turns Authlib's `mismatching_state` (app opened at another address than `PUBLIC_URL`) and `access_denied` into messages with a fix. Google only redirects to localhost or `https://`, so a LAN address is refused; phones need an HTTPS tunnel. The session-cookie key is made once in `data/session_secret`.
  - The session cookie is signed by `web/sessions.py::ClockSafeSessionMiddleware` (Starlette's, with a signer that accepts a timestamp up to 60 s in the future: WSL steps its clock back by seconds, which used to sign people out and made web tests flaky). The cookie holds only `user_id`. Pages take `user: SignedIn` (the `current_user` dependency), which redirects to `/login` when nobody is signed in. Sign-in clears the session first (no session fixation), and `safe_next` only allows same-site paths.
  - **Temporary test mode** (`web --no-login [--user U]`, until Google sign-in is set up): `WebConfig.no_login_user` makes `current_user` return that user without a session (or `session["test_user"]`, set by Settings → Switch user via `POST /test-user`, which 404s outside test mode). It needs no Google keys and refuses any `--host` but localhost. Remove it once sign-in works.
  - `get_db` opens one `db.connect(..., any_thread=True)` per request, because FastAPI may run one request's steps on different threads.
  - `web/static/tokens.css` and `app.css` are copies of `design/`; additions go in `web.css`.
  - **Scanning** (`web/scanning.py`): `cli web` loads `ModelScanner` once (about 4 s; a lock lets only one scan run at a time) and passes it to `create_app(..., scanner=)`. Tests pass `FakeScanner` (`tests/test_web_scan.py`: real `scan_photo` with the classic detector and `HalvesEmbedder`). The `Scanner` protocol also has `reload()`: `ModelScanner.reload` re-runs `load_index` (which applies the head) and builds a new `AIDetector()` under its lock, after an admin install; every fake needs one.
    - `POST /scan` → `scan_photo` → `start_review` writes `data/pending_scans/<token>/` (`scan.json`, the photo, `card-N.jpg` crops) → 303 to `/scans/{token}` (Post/Redirect/Get, so refreshing never rescans).
    - A pending scan is a folder, not memory (it survives restarts) and not `collection.db` (it's temporary). `web/pending.py::PendingFolders(root, what, fix)` owns the tokens and folders for any review in progress (`scanning.pending_scans(dir)` for scans; bulk add will use `data/pending_imports/`): `create`, `folder(token)` (refuses unsafe tokens), `check_user`, `remove`, and `remove_old` (folders untouched for a day, by mtime, deleted on the next `create`). Another user's token or a bad one gets the same `NotFound` (404). Each feature keeps its own dataclass and JSON inside the folder.
    - `POST /scans/{token}` saves the radio choices first. `action=search-N` adds `search_by_name` results to card N; `action=save` runs `store_photo` + `db.save_scan` (the same checks as the CLI), then deletes the folder. A choice that wasn't offered is ignored.
    - `ScannedCard.how` (moved from the CLI) gives the "How:" line; `scan.py::decode_photo` and `store_photo` are shared with the CLI.
  - **Errors** (step 6.5): `error_page()` renders `error.html` with a fix and, if someone is signed in, the nav. Handlers cover `PermissionDenied` 403, `NotFound` 404 (both `PipelineError` subclasses in `errors.py`, so the CLI shows them like any error), `PipelineError` 400, Starlette 404/405, `RequestValidationError` 400 and any other exception 500. Never return FastAPI's default JSON errors. `tests/test_contrast.py` checks WCAG AA for the colour pairs in `tokens.css`.
  - **Sharing** (step 6.4): `owner_access()` in `deps.py` turns `/u/{owner}` into (owner id, level) or raises `PermissionDenied` (`errors.py`, a `PipelineError` the app answers with 403; same answer whether or not the collection has cards) / `NotFound` (404). `/collection` and `/u/{owner}` share `collection_page()`; `/u/<my name>` redirects to `/collection`. Tiles link to `/u/{owner}/cards/{id}`, whose +/− forms post `change=add|remove` (edit access only; the card stays shown at 0 so a mistake can be undone). `POST /share` takes `viewer`, `level` and `remove`; mistakes re-render Settings with the message (400). `db.shared_with` / `db.shares_of` list shares; `db.find_user_id` returns `None` for an unknown name.
  - `GET /collection` takes its filters from the query string (`q`, repeated `domain`, `type`, `sort`). The filtering and sorting live in `web/collection_view.py` as plain functions, and unknown values are ignored rather than refused. The tile and grid are macros in `templates/cards.html`, and card pictures are served from `data/images/` at `/images/` without sign-in, because they're public catalog images.
- **Prices** (`catalog/prices.py`, `docs/price-plan.md`): TCGplayer market prices via **tcgcsv.com** (TCGplayer's own API takes no new developers). Riftbound is category 89; one price list per group (set).
  - `fetch_prices` saves raw replies to `data/raw_prices/<UTC time with microseconds>/` with a sha256 manifest; tcgcsv needs a real `User-Agent` (`USER_AGENT`) or it replies empty. `build_prices` validates (unknown `subTypeName` → extend `FINISHES`) and rebuilds `data/prices.db` atomically, refusing a >10% shorter list without `--allow-shrink`.
  - Cards match by `cards.tcgplayer_id` = `productId` (1,197/1,320 priced). `card_prices()` ATTACHes prices.db to catalog.db; no prices.db means no prices, not an error.
  - `CardPrice.for_finish(f)` falls back to the other finish when the card isn't sold in `f`; `finish_for(wanted)` is **the one finish rule**: `wanted` if the card is sold that way, else the finish it is sold in (module-level `finish_for(prices, card_id, wanted)` keeps `wanted` for an unpriced card). `db.FINISHES` is the one list of finishes; prices builds `TCGCSV_FINISHES` from it; `collection_value(finishes, prices)` sums copies × price per finish. Pages only read prices.db, never fetch.
- **Finishes (schema v4):** `collection_entries` has `finish` ('normal'/'foil') in its primary key, `scan_cards.chosen_finish` records the choice. `db.collection()` sums finishes; `db.collection_finishes()` keeps them apart; `add_cards`/`remove_card` take `finish=`. Scans start from `finish_for(..., "normal")` (CLI `scan --foil` asks for foil); the web review page has a Normal/Foil toggle; both save `finish_for(chosen card, wanted)`, so a card sold in one finish only always gets that one. The card page has a stepper per finish.
- `collection/owned.py`: `load_owned(con, viewer, owner, catalog_db, prices_db) -> OwnedCollection` (`finishes`, `quantities`, `details`, `prices`, `prices_from`, `value`, `missing`) loads a whole collection for display, through `db.collection_finishes` (so the permission check applies). Used by the collection page and CLI `collection`; the card page (one card) and `/shared` (counts only) read `db` directly.
- `collection/key_cards.py` (groundwork for recommending top decks, plan in `docs/top-decks-plan.md`): `key_cards(con, viewer, owner, catalog_db, prices_db, threshold=KEY_CARD_PRICE)` lists the owned card **names** whose cheapest printing and finish is ≥ $10, most expensive first. It is **computed on demand, never stored** (decided with the user: prices and collections change daily; store it only if it ever slows pages down).
  - `deck_names(catalog_db)` gives each card id the name a decklist uses: `printed_name` without the tag, grouped by `normalise`, because VEN writes "Rengar, Trophy Hunter" where other sets write "Rengar - Trophy Hunter" (16 champions). The display spelling is the alphabetically first (" - ").
  - Cheapest-way-to-own, so a common with a $15 foil isn't a key card. A name without any price is never a key card. On 2026-10-23 data: 24 key names out of 849 priced.
  - `collection/demo.py` (`demo-users`): four `demo-` users for trying sharing; `db.delete_user` (only used by `--remove`) deletes a user and every row pointing at them.
- `collection/scan.py`: `load_photo` (JPG, PNG or HEIC, with EXIF rotation applied) → `scan_photo` → `review_interactively` / `review_automatically` → `save_reviewed_scan`.
  - Saving stores the photo once (named by its sha256) and writes the scan and the chosen cards in one transaction.
  - The review functions take `ask`/`show`/`search` callables, so the web app can reuse them and tests can fake them.

## Data facts (verified against the API, 2026-10)

- There are 1,451 raw cards, giving 1,320 after de-duplication, across 8 sets.
- `classification.domain` is a list.
- `riftbound_id` is **not** unique. Only `id` is unique.
- 71 cards are `landscape` (battlefields).
- The last benchmark, with the identification layer (seed 0, 300 photos), gave 98.0% top-1, 100% top-3 and 99.7% same-name; real photos gave 22/22 with code → name → picture (on the old photo set; `data/real_photos/` is per machine and gitignored. On 2026-10-14 the 2 phone photos `IMG_9360`/`IMG_9361` gave 9/9 names, with their labels written by reading the cards). Before the layer: 96.3% top-1, 98.7% top-3 and 98.3% same-name. Most misses are the right card in another printing (Signature vs Overnumbered share the same art). "Nasus, Ascended" attracts several wrong matches, a known CLIP weakness; if accuracy needs to improve, try DINOv2 embeddings.
- Detection: about 95% recall over seeds 0–2. Most misses are borderless full-art cards with soft edges on a similar-coloured table. Table difference was first limited to light tables, but once the corner-angle check existed it helped on every table, so that rule was removed.
- Different card records can share the same image (1,172 distinct images), so image matching can't tell those apart. The UI must let the user choose between them.
- `tests/conftest.py` has:
  - `make_card(n, **{"dotted.key": value})` and `write_raw()` for catalog fixtures, plus the `small_catalog_db` fixture (cards c1–c4) and `text_catalog_db` (codes, names and a shared TCGplayer id, for `test_match.py` and `test_read_text.py`);
  - `fake_card` / `card_like_fake` for generated card images (the trained detector needs the card-like fakes);
  - `rectangle`, and `HalvesEmbedder` (a fake embedder that notices rotation).
- **Catalog safety:** an empty download is a validation error, and `build_db` refuses a catalog more than 10% smaller than the current one unless given `--allow-shrink`.

## Where to read more (`docs/`)

An assistant that can't open the repo should ask for the file it needs from this list.

- `code-guide.md`: every module, file by file, and how the AI models work. `code-walkthrough.md`: what happens, step by step, for each command.
- `database-schema.md`: the three SQLite files (`catalog.db`, `collection.db`, `prices.db`) and their tables.
- Plans with their recorded decisions: `web-design-plan.md` (step 6, done), `price-plan.md` (done), `bulk-add-plan.md` (done), `refactor-plan.md` (done), `admin-dashboard-plan.md` (done), `top-decks-plan.md` (**next, not built**).
- `google-login.md`: setting up the Google sign-in keys in `.env`.
- `diagrams/`: six presentation slides of the pipelines (overview, catalog, scan, identification, training, multi-user web).

# Refactor plan (before bulk add)

**Why now:** the project grew from a catalog pipeline into a multi-user web app with
scanning, sharing and prices. Several pieces grew by accretion: `web/app.py` is one 350-line
`create_app()` closure, `cli.py` is 590 lines covering five areas, data paths are rebuilt
by hand everywhere (`data_dir / "catalog.db"` appears 20+ times), and the code that
matches typed names/codes to cards lives inside the OCR module. Bulk add
([bulk-add-plan.md](bulk-add-plan.md)) needs matching without OCR, many-copy writes,
another pending-review flow and new routes, so these are cleaned up first.

**Rules for every step:**
- Update CLAUDE.md in the same commit as the code it describes.
- **No behaviour change.** Same pages, URLs, CLI commands, output, database schema.
  `uv run pytest` and `uv run mypy` pass after every step; each step is its own commit.
- Keep the project's conventions (CLAUDE.md): type hints everywhere, `PipelineError(message, fix)`,
  heavy imports (PyTorch, CLIP, Ultralytics, RapidOCR) only inside the commands/classes that use them,
  every collection read/write through `collection/db.py`, comments that explain decisions.
- Prefer moving code over rewriting it, so `git log -M` / blame still follows it.

## Review

A second agent reviewed this plan against the code (2026-10-21) before anything changed.
Accepted, with the reasons:

- **Order changed** so no step redoes another: test helpers first (later steps then edit
  them once), errors, paths, the CLI and web splits (which use the paths), then matching,
  lookups and writes.
- **Real bugs found:** CLI `scan --foil` saves normal-only cards as foil (the web review
  corrects this, the CLI didn't), and the Normal/Foil list was defined twice
  (`db.FINISHES`, `prices.FINISHES`). Both fixed here, with one shared finish rule.
- **Matcher API corrected for bulk add:** a TCGplayer id is *not* unique (678054 is two
  "Viktor - Leader" cards), so lookups return lists; typed codes like `OGN-202` have no
  `/total`; fuzzy matching every key costs about 12 ms per line, so exact full names are a
  dictionary lookup first; champion-name keys ("Jinx") are only right for OCR.
- **Kept simpler:** no `prices/` package (prices.py is readable as it is), no move of
  `data/pending_scans/` (bulk add gets `data/pending_imports/`), no compatibility alias,
  fewer new web modules, and the pending store only owns tokens, ownership and expiry.
- **mypy keeps checking:** the web app's settings live in one typed `AppState` instead of
  untyped `app.state.x`, and CLI commands receive `DataPaths` as a typed argument
  instead of `args.paths`.
- CLAUDE.md is updated **in each step**, not at the end.

## Progress (stopped 2026-10-21; pick up here)

| Step | State |
|---|---|
| 1. Test helpers | **Done** (`45c36c7`) |
| 2. Shared error types | **Done** (`0fdf2a9`) |
| 3. DataPaths | **Done** (`e156648`) |
| 4. CLI package | **Done** (`de7e2f9`) |
| 5. Split the web app | **In progress**: see below |
| 6–11 | Not started |
| Bulk add ([bulk-add-plan.md](bulk-add-plan.md)) | Not started: after step 11 |

**Step 5, where it stopped.** Two new modules are written and committed, but **nothing
uses them yet**. `web/app.py` still holds the working originals, so the app and the
251 tests are unchanged.
- `web/deps.py`: `AppState` + the typed `app_state()`/`State` dependency, `User`,
  `get_db`/`Database`, `find_signed_in_user`, `current_user`/`SignedIn`, `NotSignedIn`,
  `owner_access`, `SHARE_FIX`, `collection_filters`/`CollectionFilters`, `templates`,
  `money`, `avatar_colour`, `page()`.
- `web/error_pages.py`: `error_page()` and `install_error_handlers(app)`.

To finish step 5:
1. Create `web/routes/` with `__init__.py` and four routers (`router = APIRouter()`).
   Move the route bodies from `create_app()` unchanged, except: read paths from
   `st: State` (`st.paths.catalog_db`, `st.paths.prices_db`, `st.paths.images`,
   `st.paths.pending_scans`, `st.paths.scans`), the login provider from `st.login`,
   and the scanner from `st.scanner`.
   - `routes/auth.py`: `/`, `/login`, `/login/google`, `/auth/google`, `/logout`, and `safe_next`.
   - `routes/collection.py`: `collection_page()`, `/collection` and `/u/{owner_name}`
     (both take `filters: CollectionFilters`), and the card page GET/POST.
   - `routes/scan.py`: `/scan` GET/POST, `/scans/{token}` GET/POST, and the crop route.
     `MAX_PHOTO_BYTES` moves here.
   - `routes/sharing.py`: `/shared`, `settings_page()`, `/settings`, `/share`, `/test-user`.
     Keep calling `db.shared_with` through the module: `tests/test_web.py`
     monkeypatches it.
2. Shrink `web/app.py` to `create_app(config, login=None, scanner=None)`:
   - store `app.state.riftdex = AppState(config, config.paths, login or GoogleLogin(config), scanner)`;
   - add the session middleware (keep its comments) and the `/static` and `/images` mounts;
   - call `install_error_handlers(app)` and `app.include_router(...)` for each router.
   - Remove everything that moved.
3. Update the test imports: `avatar_colour` now comes from `web.deps`
   (`tests/test_web_sharing.py`), and `safe_next` from `web.routes.auth` (`tests/test_web.py`).
4. Check: `uv run pytest`, `uv run mypy`, and `uvx ruff check --select F401,F811 src tests`.
   Then a live run of `web --no-login` on scratch data (scan, review, collection, card page, sharing).
5. Update CLAUDE.md's `web/` section (it still describes `app.py` as holding
   everything), then commit as "Refactor 5/11".

**Tips for the next session.**
- Scratch data for live checks: make a folder holding symlinks to `data/catalog.db`,
  `data/images`, `data/index` and `data/prices.db`, then run
  `uv run riftbound-card-db --data-dir <folder> web --no-login --port 8013`.
- `uvx ruff check --select F401,F821,F811` quickly finds imports left over after moving code.

## Steps (in this order; each is one commit, tests and mypy green after each)

### 1. Test helpers in one place (was R11)
`FakeGoogle`, `make_config`, `sign_in`, the `google` fixture (defined twice) and
`fake_tcgcsv`/`PRICES` move to `tests/web_helpers.py` and `tests/conftest.py`, so test
modules stop importing each other (`from test_web import …`).

### 2. Shared error types (was R2)
`NotFound(message, fix)` moves to `errors.py` as a `PipelineError` subclass next to
`PermissionDenied`, with no scan-specific default text: the scan review raises its own
message. The web app maps NotFound → 404, PermissionDenied → 403, PipelineError → 400.

### 3. One object for every data path (was R1)
`paths.DataPaths(data_dir)`: `catalog_db`, `collection_db`, `prices_db`, `images`, `index`,
`scans`, `pending_scans`, `raw`, `raw_prices`, `snapshot`, `real_photos`, `benchmarks`,
`session_secret`, `identifier_runs`, `detector_dataset`, `detector_runs`,
`identify_result`. Commands become `cmd_x(args, paths)` (a typed dispatch table). Only the
edges (CLI, web, loaders) take `DataPaths`; library functions keep taking plain `Path`s.

### 4. Split the CLI into a package (was R10; a pure move)
`cli/__init__.py` (`main`, parser, dispatch), `cli/catalog.py`, `cli/collection.py`,
`cli/vision.py`, `cli/web.py`. Entry point `riftbound_card_db.cli:main` unchanged.
`acting_users(con, args)` replaces the three copies of the viewer/owner lookup. Heavy
imports stay inside commands; the redundant local import in `cmd_prices` goes.

### 5. Split the web app (was R8, simpler)
- `web/deps.py`: `AppState` (frozen: paths, config, login provider, scanner) and its typed
  `state()` dependency, `User`, `get_db`, `current_user`/`SignedIn`, `owner_access`
  (bulk add into a shared collection needs it), `page()`, `templates` and the template
  helpers (`money`, `avatar_colour`), and one `CollectionFilters` query dependency
  (used by `/collection` and `/u/{owner}`).
- `web/error_pages.py`: `install_error_handlers(app)` (handlers must be on the app, not a router).
- `web/routes/`: `auth.py`, `collection.py`, `scan.py`, `sharing.py`.
- `web/app.py`: `create_app()` builds `AppState`, middleware, mounts, handlers, routers.

### 6. Card matching leaves `vision/` (was R3, corrected)
`catalog/match.py`: `normalise`, `name_keys`, code parsing and `CardMatcher` (was
`CatalogText`, no alias) with:
- `cards_for_code(text)` (printed code with `/total`, as today) and
  `cards_for_set_number(set_code, number)` (typed `OGN-202`);
- `cards_for_name_fragment(lines)` (today's OCR matching, OCR thresholds unchanged);
- `cards_for_full_name(text)` (exact, normalised full name, a dict lookup) and
  `close_full_names(text)` (fuzzy, only for misses, `get_close_matches` with its quick pre-filter);
- `cards_for_tcgplayer_id(id) -> list[str]`.
`CardTextReader` takes a `CardMatcher` instead of building its own. Tests move to `tests/test_match.py`.

### 7. Catalog lookups return domains; `placeholders()` (was R4)
`CardInfo` gains `domains: tuple[str, ...]` (one extra query in `card_details` and
`search_by_name`, via a small row helper since `CardInfo(*row)` no longer fits).
`card_domains()` and `Tile.domains` go; templates read `t.card.domains`. `placeholders(n)`
lives in `catalog/lookup.py` and replaces four copies of `",".join(["?"] * n)`.

### 8. One finish rule (new, from the review)
`db.FINISHES` is the one list (`prices` builds its tcgcsv mapping from it).
`CardPrice.finish_for(wanted)` returns `wanted` if the card is sold that way, else the
finish it is sold in. Used by the CLI scan (fixes `--foil` on normal-only cards), the web
review (replaces `saved_finish`) and later bulk add.

### 9. Collection loader (was R6, narrower)
`collection/owned.py`: `load_owned(con, viewer, owner, catalog_db, prices_db) -> OwnedCollection`
(`finishes`, `quantities`, `details`, `prices`, `missing`, `value`). Used by the collection
page and CLI `collection`. The card page (one card) and `/shared` (counts) stay as they are.

### 10. Many-copy writes (was R7)
`add_copies(con, viewer, owner, copies: Mapping[tuple[str, str], int], catalog_db)`:
every quantity ≥ 1, every finish checked, one `executemany` with
`quantity = quantity + excluded.quantity`. `_add_copies_sql` stays separate for use
inside other transactions (`save_scan` now, `save_import` later). `add_cards` becomes a
wrapper.

### 11. Pending-review folder helper (was R9, slimmer)
`web/pending.py`: `PendingFolders(root, what)` owns token creation and validation, the
owner check (`NotFound` with "no {what} to review"), the folder, and expiry (folder
mtime, so an active review isn't deleted). Each feature keeps its own dataclass and JSON.
The scan review uses `PendingFolders(paths.pending_scans, "scan")`.

## Not in this refactor
- No schema change (v5 belongs to bulk add).
- No change to the vision/training code beyond imports (`synthetic.py`, `evaluate.py`,
  `train_*` are stable and benchmark-sensitive: never reorder `synthetic.py`'s rng calls).
- No new dependencies.
- `catalog/prices.py` stays one module (the review found it readable at 340 lines).

## How it's checked
- After each step: `uv run pytest`, `uv run mypy`, and `uv run riftbound-card-db --help`
  (the CLI still starts and lists every command).
- Import-time check: `python -X importtime -c "import riftbound_card_db.cli"` must not pull in
  torch/open_clip/ultralytics/rapidocr (simple commands stay ~0.4 s).
- At the end, the live check used during development: `web --no-login` on scratch data,
  upload `IMG_9360.jpeg`, review, save, collection value, card page, sharing.

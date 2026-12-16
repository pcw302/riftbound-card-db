# Code guide: every module, and the AI models

This is a high-level tour of the code, module by module. It goes into detail only where you need it to understand *why* the code works the way it does. Read it with the code open beside it. Written 2026-10-10, at commit `8ea6bf4`.

---

## The big picture

The project does two jobs:

1. **Keep a local copy of every official card** (the *catalog*), plus a searchable "fingerprint" of every card image.
2. **Turn a photo of cards into entries in your collection:** find the cards, work out which ones they are, let you confirm, and save.

```
                 ONE-TIME / WHEN A NEW SET COMES OUT  (`update`)
  Riftcodex API ─► catalog/fetch ─► catalog/checks ─► catalog/build ─► data/catalog.db
                                                                   │
  Riot image CDN ◄────────────── catalog/images ◄──────────────────┘
        │
        ▼
  data/images/*.jpg ─► vision/embed (CLIP) ─► vision/index ─► data/index/

                 EVERY PHOTO  (`scan` or `identify`)
  photo ─► vision/ai_detect (YOLO: where are the cards?) ─► one flat image per card
        ─► vision/identify (CLIP + index: which card is it?) ─► top-3 guesses
        ─► collection/scan (you confirm or correct) ─► collection/db ─► data/collection.db
```

**Two rules show up everywhere:**
- **Fail loudly with a fix.** Every expected problem raises `PipelineError(message, fix)` (in `errors.py`). The CLI catches it in one place and prints both parts. A Python traceback therefore always means a real bug, never bad input.
- **Never trust data you didn't check.** Downloads are checksummed, every card is validated, the index knows which catalog it belongs to, and nothing is saved to your collection without your confirmation.

---

## Shared basics

| Module | What it does |
|---|---|
| `errors.py` | `PipelineError`, the single error type, always carrying a suggested fix. |
| `files.py` | `sha256_of` (a fingerprint of a file) and `read_json_object` (read JSON, turning every kind of bad file into a `PipelineError`). |
| `paths.py` | Finds the project folder from the code's own location, so commands work from any directory. `DATA_DIR`, `MODELS_DIR`. |

---

## `catalog/`: the official card list

### `fetch.py`: download
- Asks the Riftcodex API for all cards and sets, 100 per page, until the last page.
- Pages are requested in a fixed sort order, so they can't shift while it's paging.
- Saves the responses **unchanged** in `data/raw/<time>/`, plus a `manifest.json` with each file's checksum.
- **Why unchanged:** every later step reads from this folder, never from the API. The same folder always produces the same catalog, which is what makes results reproducible.

### `models.py`: what a valid card looks like
- Pydantic classes (`Card`, `Set` and their parts) describe each field's type. Turning JSON into a `Card` checks it automatically.
- **Extra rules:** no negative stats, image URLs must use https, and rarity, type, domain and so on must come from known lists (`ALLOWED_RARITIES` …).
- **On purpose:** an unknown value is an *error* that says which list to extend, rather than being accepted silently.

### `checks.py`: validate a whole download
`validate_raw()` runs every check and **collects all problems before failing**, so one run shows everything that's wrong:
1. **Checksums:** files must match their manifest, so hand edits and corruption are caught.
2. **Not empty:** a download with no items is an error, because the API is probably down.
3. **Totals:** item counts must equal the API's reported total, which catches missing pages.
4. **Each record:** checked against `models.py`.
5. **Whole download:** ids must be unique, and every card's set must exist.
6. **Duplicates:** `drop_stale_duplicates` removes stale copies of cards the API lists twice. This is a documented rule: when one copy has no TCGplayer id, it's the stale one.

Problems are either `error` (stop) or `warning` (print and continue).

### `build.py`: write `catalog.db`
- **Rebuilt from scratch** every time, into a temporary file, then swapped in (`os.replace`). A crash can never leave a half-written database.
- **`check_not_shrunk`** refuses a catalog more than 10% smaller than the current one, unless `--allow-shrink` is given. This came from the code review: an incomplete download must not replace a good catalog.
- **Tables:** `sets`, `cards`, `card_domains`, `card_tags`, and `build_info` (which download built this database). See `docs/database-schema.md`.

### `images.py`: card pictures
- Downloads each **distinct** image once: 1,555 cards share 1,406 pictures (2026-12-15), for example a card and its "(Metal)" version.
- Shrinks each to at most 520 px as a JPEG (about 40 KB instead of 780 KB).
- **Resumable:** files that already exist are skipped, and each file only gets its final name once it's complete.
- Downloads 8 images at a time, because the time is mostly spent waiting on the network.

### `browse.py`: the Cards page's filters

Every catalog card, filtered the way card-database sites do it (Piltover Archive and OpenRift offer the same set): name or rules-text search, domain, rarity, set, type, supertype, tag, energy / might / power ranges, plus owned / missing. `CatalogFilters.from_query` reads them from the address (unknown values are dropped), `find_cards` turns them into one SQL query made of fixed text and `?` values, then the owned filter, sorting and paging (96 a page) are plain Python. `card_facts` gives the card page its numbers, rules text, artist and tags.

The default "set" sort shows newest set first: each set's ordinary cards, then its special printings (alternate art, overnumbered, signature, Showcase rarity, a `SPECIAL_TAGS` name tag such as "(Metal)", or a collector number above the set's printed total), and at the very bottom of the list every set's runes, then every set's battlefields (`SECTIONS`). Basic runes look the same in every set, so `merge_runes` shows each as one entry standing for all its printings (`CatalogCard.ids`); owned counts add them up. The page shows them as one continuous grid in that order, without headings.

### `supplement.py`: sets Riftcodex doesn't list

Radiance isn't in the Riftcodex API, so it comes from RiftHunt's free bulk download, saved unchanged next to the Riftcodex files and turned into Riftcodex-shaped records when validating. The cards' ids are their printed codes. Why, and what to do when Riftcodex adds the set: `docs/radiance-plan.md`.

### `lookup.py`: read card details
- `card_details(ids)` and `search_by_name(text)` return `CardInfo` objects, which have `.label()` for display: "Jinx - Loose Cannon (OGN #251, Rare)".

---

### `prices.py`: TCGplayer prices ([price-plan.md](price-plan.md))

`fetch_prices` downloads every group's price list and product list from tcgcsv.com, unchanged and with checksums. `build_prices` rebuilds `prices.db` from them. It also fills in TCGplayer ids the catalog lacks (`match_products`): a card with no id gets the one product of its set with its printed number (`printed_number("ven-084a-166")` = `084a/166`). The id goes into the `card_products` table, which is never written back to `catalog.db`, so the catalog stays built from its own source alone. Several products with one number, a product another card already has, or none: no id, and `prices` lists the card. `card_prices` uses the catalog's id first, then the filled one.

## `vision/`: where the AI is

### The AI models in one table

| | **YOLO11n-OBB** (finds cards) | **RapidOCR** (reads text) | **CLIP ViT-B/32 + our layer** (recognises the picture) |
|---|---|---|---|
| Question | *Where* are the cards? | What do the code and name say? | Which official picture is this? |
| Output | A tilted rectangle per card | Text lines | 512 numbers per image |
| Did we train it? | **Yes,** fine-tuned on simulated photos (about 2 hours) | No, used as shipped | CLIP: no. **The 512×512 layer on top: yes** (about 7 minutes) |
| File | `models/card_detector.pt` (5.6 MB) | Inside the `rapidocr` package | CLIP: downloaded once (580 MB, `~/.cache`); layer: `models/identify_head.npy` (1 MB) |
| Code | `ai_detect.py`, `train_detector.py` | `read_text.py` | `embed.py`, `index.py`, `identify.py`, `train_identifier.py` |

**Order for identifying a card** (agreed with the user): printed code → printed name → picture. See `collection/scan.py` below.

### `embed.py`: CLIP, image → 512 numbers
- **What CLIP is:** a neural network trained by others on hundreds of millions of image–caption pairs. Similar-looking images get similar numbers (an *embedding*).
- **`pad_to_square`:** CLIP crops the middle square of every image, which would cut off a card's name and text. Padding the card onto a black square first keeps the whole card in view.
- **Length 1:** each vector is scaled to length 1. A dot product of two such vectors is then their *cosine similarity*, from about 0 (unrelated) to 1 (identical).
- **`ImageEmbedder`** is a *Protocol*: "anything with an `embed()` method". Tests pass a tiny fake, so they never load the real model.

### `index.py`: the searchable fingerprint of every card
- **`embeddings.npy`:** one row of 512 numbers per official image (1,406 rows on 2026-12-15).
- **`entries.json`:** which image each row is, which card ids use it, and whether it's landscape.
- **`manifest.json`:** the model name, **which catalog it was built from**, and a checksum.
- **`load_index` refuses** an index that's missing, damaged, built with another model, or built for a different catalog. It says "run `update`" instead of quietly matching against an outdated card list.
- **`Index.nearest`** is the search itself. It multiplies the photo's vector by every card's vector (one matrix multiplication) and keeps the top scores.

### `identify.py`: which card is this crop?
- **Why rotations:** we don't know which way up a card was photographed, and battlefield cards are wider than tall. So each crop is tried at 0°, 90°, 180° and 270°.
- **Matching shape to shape:** upright and upside-down views are only compared with portrait cards, and sideways views only with landscape ones. The benchmark showed that sideways views of normal cards sometimes matched an unrelated card by accident.
- **One batch:** every rotation of every crop is embedded in a single call, which is much faster. The comments explain how the results are then sorted back per crop.
- **The identification layer:** photo vectors pass through `index.project()`, so they're re-mapped the same way as the official ones.
- **The "please confirm" threshold** depends on the layer, because it changes the scale of the scores: 0.80 for plain CLIP, 0.50 with the layer. Both come from the `evaluate` threshold table, where they flag every wrong-*name* match and few correct ones (24% and 4%).

### `read_text.py`: reading the printed code and name
- **The code** in the bottom-left corner (for example `UNL · 125/219`) equals the catalog's `riftbound_id`, so reading it is exact.
  - A regular expression finds it in noisy OCR text, and the number is zero-padded (`7a` → `007a`).
  - It only counts if that code exists in the catalog, which is how the `/219` total works as a check.
  - A `P` after it puts the promo printing first.
- **The name** is matched to every way a catalog name is printed: the full name, the champion part ("Anivia"), or the subtitle. The matching uses `difflib` similarity ≥ 0.8.
  - Text shorter than 6 letters must match exactly, because "hunr" once matched "Hunter".
  - On blurry photos, finding the text often fails, so fixed strips where the title usually sits are read directly.
- **`read()` follows the agreed order:** the code first (only if the card is big enough), then the name, stopping at the first success. The `CardReader` protocol lets tests use a fake.

### `train_identifier.py`: the identification layer
- **Why:** CLIP was never trained on cards. On blurry or foil cards, it drifts toward a few "average-looking" cards.
- **What:** a 512×512 matrix W applied to CLIP's numbers. It starts as the identity matrix ("change nothing"), and CLIP itself stays frozen.
- **Data:** simulated photos of every card (normal, plus "tough" ones with foil shine and tiny blurry cards), each paired with its official picture. No hand-labelling is needed.
- **Loss:** for each photo, "which of all the official pictures (1,171 when it was trained) is yours?" That's cross-entropy over similarities, plus a small penalty for moving far from "change nothing".
- **Honest test:** 15% of cards are never trained on. On them, top-1 goes from 78.6% to 90.0% (foil/tiny photos: 60.6% to 82.9%), so it should also work for new sets.

### `detect.py`: the classic (non-AI) card finder, plus shared pieces
- **Shared by both detectors:** `Detection` (a flattened card image plus its corners in the photo), the `CardDetector` protocol, `order_corners`, `flatten` (the perspective warp that "un-tilts" a card into a 372×520 image) and `reading_order`.
- **`ClassicDetector`** looks for card-shaped outlines: edges, plus "different from the table colour", then four corners near 90°, then a card's proportions.
- **It's kept as a fallback** (`--detector classic`) and as a comparison in the benchmark. It fails on touching cards and clutter, which is why the AI detector exists.

### `ai_detect.py`: the AI card finder (default)
- **`AIDetector`** loads the trained YOLO model once, runs it on the photo at 640 px, keeps rectangles with confidence ≥ 0.5, then reuses `flatten` from `detect.py`.
- **How YOLO works, briefly:**
  - The photo passes through layers of learned filters, from edges to shapes to "a card".
  - At each spot of a grid, the network predicts "is a card centred here, and how big and how rotated is it?"
  - Overlapping guesses for the same card are merged.
  - **Why it handles touching cards:** it recognises the *pattern* of a card (border, art box, text box), not just one connected outline.

### `train_detector.py`: how the AI card finder was made
- **`write_dataset`** renders simulated photos (see `synthetic.py`) with their exact card corners as labels, in YOLO's format: "class x1 y1 … x4 y4" as fractions of the photo size.
- **`train`** starts from a YOLO model pretrained on aerial photos (*transfer learning*: it already knows tilted objects) and fine-tunes it. The settings are 1,200 + 200 photos, 30 passes, seed 0.
- **Training loop:**
  - predict on a batch;
  - measure how wrong it was (the *loss*);
  - nudge the 2.7 million parameters to be less wrong;
  - repeat.
- **Doesn't replace the model by itself:** a new model only replaces the committed one with `train-detector --install`. This came from the code review: a quick test run must never overwrite the real model.

### `synthetic.py`: fake but realistic photos
- **Used for:** training data for YOLO, and the benchmark.
- **`simulate_photo`:** one card, distorted like a phone photo (tilt, light, glare, blur, JPEG).
- **`simulate_scene`:** the old, simple multi-card photo.
- **`simulate_realistic_scene`:** the one that matters. It includes:
  - playmats, wood and light tables;
  - clutter at the edges;
  - 2–8 cards, sometimes touching or overlapping a little;
  - rounded card corners.
- **Seeded:** every random choice comes from one seeded generator, so the same seed gives byte-identical photos. **Never reorder the random calls:** that would silently change the training data and the benchmark.

### `evaluate_real.py`: accuracy on real photos (`evaluate-real`)
- **Input:** real photos in `data/real_photos/` (gitignored), with the correct card names in `labels.json`.
- **Scoring:** names right, ignoring order, using the same `scan_photo` as `scan`.
- **Why it matters:** this is the benchmark to trust first, because the simulated ones flatter anything trained on the simulator.

### `evaluate.py`: the benchmark (`evaluate`)
- **Single cards:** simulated photos of one card each, scoring top-1 and top-3 exact printing, top-1 right name, time per card, and a table of confirmation thresholds.
- **Whole photos:** realistic simulated photos, run through **both** detectors and then identification. A card counts as "found" only if the detected outline overlaps it by at least 70% (`iou`). Touching cards are reported separately.
- **Honest caveat (also in the README):** these photos come from the same simulator YOLO trained on, so they flatter it. Real photos are the true test.

### `telemetry.py`
- Turns off the anonymous usage statistics the Ultralytics library sends by default, both the saved setting and the switch inside the running program. It runs before any YOLO use.
- Stops the library from installing packages while the program runs. It used to install `pi-heif` whenever a photo couldn't be opened; HEIC photos are already read with `pillow-heif`.

---

## `collection/`: users and their cards

### `db.py`: `data/collection.db`
- **Kept separate from `catalog.db`,** so refreshing the catalog can never erase anyone's collection.
- **Built for several users from the start:**
  - `users`;
  - `collection_entries` (user, card, quantity);
  - `collection_shares` (owner → viewer, `view` or `edit`);
  - `scans` and `scan_cards`: every scan, with what the app guessed and what you chose.
- **Permissions in one place:** every read or write goes through `can_view` / `can_edit`, and `require()` raises a clear error otherwise. A future web app or login can't bypass that.
- **Schema versions:** the database stores its version (`PRAGMA user_version`). To change the schema later, add an SQL step to `MIGRATIONS`. `connect()` applies the missing steps, each in a transaction, so your existing collection is upgraded, never thrown away.
- **"Add one, or increase the quantity":** the SQL `INSERT … ON CONFLICT … DO UPDATE` does this in one statement. The comments in the file explain it.
- **One transaction per scan:** `save_scan` records the scan and adds the cards together. Either everything is saved or nothing is.

### `trading.py`: trades between players
- **Propose, then answer:** `create_trade` saves what the requester gives (`offer`) and asks for (`demand`); nothing moves yet. Only the recipient can `accept_trade` or `decline_trade`; only the requester can `cancel_trade` (which deletes a pending trade).
- **Checked twice:** each player must have the copies when the trade is proposed *and* when it is accepted, because cards can be removed or traded away in between. Accepting moves both sides in one transaction, so a trade happens completely or not at all.
- **Collections only through `db.py`:** the copies are checked, taken and added by `db._require_copies_sql`, `db._take_copies_sql` and `db._add_copies_sql`.
- **Web pages:** `web/routes/trading.py` (`/trades`, `/trades/new/{player}`, and `/trades/{id}/accept|decline|cancel`).

### `decks.py`: saved decks
- **Who may do what:** the owner sees and changes a deck; anyone signed in sees a public deck and can `copy_deck` it; another user's private deck is the same `NotFound` as no deck.
- **What is refused:** unknown card ids, a card in a section that can't take its type (`rules.SECTION_TYPES`), and more than 12 copies of a card in a section. Everything else (40 cards, 3 copies, domains, bans) is a rule `decks/rules.py` reports, so a half-built deck can be saved.
- **Web pages:** `web/routes/decks.py` (below).

### `scan.py`: from photo to saved cards
The steps are separate functions so the CLI (now) and the web app (next) can share them:
1. **`load_photo`:** reads JPG, PNG or HEIC (iPhone photos) and applies the phone's "rotate me" note (EXIF).
2. **`scan_photo`:** detector → `identify` → a list of `ScannedCard`. It raises a `PipelineError` with photo tips if nothing is found. Each card is decided in the agreed order:
   - **`identify_by_picture`:** the CLIP match is always made first, as the fallback.
   - **`use_printed_text`:** a sharper 3× crop is read. A read **code** decides the card (confident). Otherwise a read **name** limits the choice to cards with that name, ranked by the picture (confident if read well). Otherwise the picture match stands.
   - `ScannedCard.source` says which one decided (`code`, `name` or `image`), and `identify` prints it.
3. **Review:**
   - `review_interactively` asks about each card: Enter to accept, a number to pick another guess, `s` to skip, or text to search by name.
   - `review_automatically` (`--auto`) accepts confident matches only. It skips unsure cards and cards whose picture is shared by several printings, because only a person can tell those apart.
   - The review functions receive `ask`/`show`/`search` as parameters. That's why tests can fake a user, and why the web app can reuse them.
4. **`save_reviewed_scan`:** keeps one copy of the photo (named by its checksum) and calls `db.save_scan`. **Nothing is saved before this step.**
- **`draw_outlines`:** the photo with numbered outlines, green for confident and orange for unsure. `identify` uses it.

---

## `decks/`: the deck builder ([deck-builder-plan.md](deck-builder-plan.md))

- **`rules.py`:** `check_deck(deck, cards, champion_names, banned) -> list[Problem]`, the constructed rules (Core Rules 103, Tournament Rules 402/601) as plain checks on `{section: {card id: copies}}`. Cards are compared by decklist name (`key_cards.deck_names`), because copies and bans count names, not printings. A Legend's champion tag is its tag that names a champion (`champion_tags`: the Kennen Legend is also tagged Yordle).
- **`banned.py` + `banned.json`:** the ban list, a committed file with dates and its source; `load_banned` refuses a damaged one, `check_names` (CLI `deck bans`) a name no card has.
- **`cards.py`:** the whole catalog as `DeckCard`s, read once and kept until `catalog.db` changes; `one_per_name` (one search result per name: the ordinary printing, not a promo or special one, so the price shown is the usual one); `search` (the builder's search: match any printing, show the ordinary one); `ordinary_printing` (what an import saves for a card); `basic_runes`.
- **`text.py`:** decklist text. Export writes Riot's sectioned format; import reads it (headers optional) with bulk add's line reader and matcher, and refuses the whole list if any line isn't exactly one card, naming every such line. A list without a `Champion:` header gets its Chosen Champion picked out of the main deck. Tabletop Simulator lines (`OGN-265-1 …`) are read too.
- **`code.py`:** deck codes, the strings most deck sites share (Piltover Archive's open format, re-written in Python from its library). Decoding: base32 → bytes → cards grouped by copy count, set and variant. A code has no sections, so cards are sorted by type and the Chosen Champion's copy is taken out of the main list. Encoding does the reverse (the deck page's "Deck code"). See [deck-import-plan.md](deck-import-plan.md).
- **`links.py`:** a Piltover Archive deck link → its deck code (one page download, from an address rebuilt from the deck's id). Other sites' links get a message saying to copy their code.
- **`importing.py`:** `read_deck`, the one import box: decides whether the pasted text is a link, a code or a list. What can't be read comes back as `ImportProblem`s (the rest is still imported), which the deck keeps until its owner fixes them in the builder.
- **Neeko** (`rules.py`): a deck with "Neeko, Blending In" needs 3 extra Legends with different names, in their own section (`extra_legend`), outside the 40.
- **`summary.py`:** needed / owned / missing per name over the viewer's own collection, the cost of the missing copies at the cheapest printing and finish, unpriced copies counted apart; the energy curve and type/domain counts; `split_runes` (6/6, the default) and `runes_by_power` (runes in proportion to the deck's power costs). Runes are never counted as owned or missing.
- **Web:** `web/deck_view.py` puts a deck page together (sections, pictures, owned/missing, problems, cost) and `web/routes/decks.py` has the pages: `/decks` (yours and Community), `/decks/new`, `/decks/import`, `/decks/{id}`, `/decks/{id}/edit` (the builder) and the POSTs. + / − are plain forms; the builder's script sends them with `X-Deck-Panel: 1` and swaps in the returned panel (`deck_panel.html`).

## `admin/` and `web/routes/admin.py`: the admin page
- `admin/stats.py` holds the pure reads behind `/admin`: `scan_stats` (how often the first guess was kept, per ISO week), `latest_json` (newest benchmark or report file), `data_status` (sets, card counts, newest download, whether the index matches the catalog) and `detector_curve` (mAP per epoch from `results.csv`). Each returns `None` when there is nothing yet, and the page then says "Not run yet" with the command that makes it.
- `admin/jobs.py` and `admin/runner.py` run long commands (update, training, benchmarks) for the admin page. A job is a folder in `data/admin_jobs/` with `job.json` (who, when, which step, exit code), `plan.json` (the fixed CLI steps of its kind, from `JOB_KINDS`) and `log.txt`. `start_job` starts the runner as a separate process, so the web server stays quick and the job survives page reloads; the runner runs each step as `python -m riftbound_card_db.cli ...` at lower priority and stops at the first failure. Only one job runs at a time; Stop sends SIGTERM (exit code 143), and a job whose runner died without an exit code shows as "stopped" (the pid must still be this job's runner, checked in `/proc`, so a pid reused after a reboot doesn't count).
- `admin/figures.py` draws the two validation figures (accuracy over time, and the new model vs the one in use) with matplotlib from saved results only (`make_figures`; the `figures` command prints `written` or `skipped: <reason>` per figure). Each figure has its own function that raises `Skip(reason)` when its data doesn't exist yet. Same data gives the same bytes (fixed size, no metadata), and the colours come from `tokens.css`. The admin page serves them through `/admin/figures/<name>` (admins only).
- `admin/scan_data.py` turns confirmed scans into data: each card is re-cut from the stored photo, and the photos are split into training (80%) and held-out (20%) by a seeded hash of the photo's file name. Whole photos go to one side, and the split is by photo rather than by scan because a photo scanned twice is stored once (named by its sha256). Scans of the labelled real photos in `data/real_photos/` are left out entirely, because those photos are the test set: don't scan them in the app.
- `db.scan_outcomes` (every user's scanned cards, for these totals) and `db.confirmed_scan_cards` (the confirmed cards and where they are in the stored photo, for `admin/scan_data.py`) are the two reads without a permission check. Both read only scans, never anyone's collection, and only the admin page, the figures and the admin training/evaluation commands use them.
- `admin/compare.py` handles **candidate models**. A training job ends by running `evaluate-real` twice into its folder, on the model in use (`installed.json`) and on the new one (`candidate.json`). `compare(job_dir)` turns the two into a table (cards found, false finds, names right, held-out scans right) and `no_loss`: the new model is at least as good on every row (fewer false finds counts as better; found cards are capped at each photo's own count, so false finds can't pass as found). If the two runs scored different photos or scans (different totals), or nothing at all (no labelled photos and no held-out scans, so every row is 0/0), the comparison is not usable and nothing can be installed. `install_candidate` is the install gate: no job may be running, the job must be a finished training job, the comparison must show no loss, the models in use must still be the ones the comparison measured (a `git pull` or CLI install since then makes it stale), and the new file must still be the one measured (its sha256 equals the one `evaluate-real` recorded under `models`), or nothing is copied. The copy goes to a temporary file next to the destination, is hashed again, and is then renamed into place, so the app never sees half a file. `install_head` / `install_detector` live here too, so the admin page never imports PyTorch; `vision/train_identifier.py` and `train_detector.py` re-export them for the CLI's `--install`.
- `/admin` takes an `AdminUser` (`web/deps.py`): non-admins get the same 404 as an unknown address, also for its forms. Its forms also check that the browser sent them from this app (`SameOrigin`: the `Origin` and `Sec-Fetch-Site` headers), because in `--no-login` test mode nobody signs in and another site's page could otherwise post as the test user. The page never imports torch. Actions has one button per job kind (disabled while a job runs), the running or latest job with its log, a Stop button while it runs, and the newest training job's comparison with an Install button when there is no loss. Installing copies the file and calls the scanner's `reload()`, so the web app uses the new model without a restart, then reminds the admin to commit the file under `models/`. After an `update` job finishes, the page asks to restart the web app, because scanning loaded the catalog and search index when the app started. Figures shows the PNGs drawn by `figures` in a grid (each links to the full picture; a figure not drawn yet says so) with a Redraw figures button.

---

## `cli.py`: the commands
- Each command is a small `cmd_…` function that connects the modules above.
- `make_parser` lists every command and its options, and `main` is the only place where a `PipelineError` becomes "ERROR: … Suggested fix: …" with exit code 1.
- **Main commands:**
  - `update`: fetch → validate → build → images → index.
  - `identify PHOTO`: test the recognition without saving anything.
  - `scan PHOTO`: find, identify, review and save.
  - `collection`, `user`, `share`: multi-user basics.
  - `evaluate`: the benchmark.
  - `train-detector`: rebuild the AI card finder.

---

## Tests (`tests/`, 136 tests, about 30 seconds)
- **No internet, no real CLIP model:** fake HTTP (`httpx.MockTransport`), fake embedders, and generated card images.
- **`conftest.py`** holds the shared helpers:
  - `make_card` (a valid card with one deliberate fault);
  - `write_raw` (a download folder with a correct manifest);
  - `fake_card` / `card_like_fake` (generated card images);
  - `HalvesEmbedder` (a fake that notices rotation, like CLIP).
- **Every failure the project promises to catch has a test** that checks both *that* it fails and that the message is right.
- `uv run mypy` checks the type hints on every function.

---

## Known open items
Every must-fix and should-fix item from the code review is done and tested: empty or shrunken catalogs, `--auto` and printings, telemetry, project paths, `train-detector --install`, card-id checks in `db.py`, the `remove` command, and CLI tests. So are most of the minor items: fast startup, positive number options, type checks in `fetch.py`, the build record, impossible matches, wildcard-safe search, Ctrl+C, and `scans.scanned_by` (schema version 2).

Still open, all minor:
- `data/raw/` keeps one download folder per `update`. A "keep the last N" cleanup would save disk space.
- With a custom `--data-dir`, `--source snapshot` looks for `<data-dir>/snapshot`, and its error message ("download fresh data") doesn't make that clear.

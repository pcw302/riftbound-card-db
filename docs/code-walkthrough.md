# Code walkthrough: what happens when you run each command

Updated 2026-11-17. This document follows the program **command by command**: what you type, and what the code does, step by step. For a reference organised **file by file**, see [`code-guide.md`](code-guide.md). For the databases, see [`database-schema.md`](database-schema.md).

---

## Where things stand

| Step | Status |
|---|---|
| 1. Card catalog (download, validate, store) | ✅ done |
| 2. Card images and the CLIP search index | ✅ done |
| 3. Identifying a card, plus an accuracy benchmark | ✅ done |
| 4. Finding several cards in one photo | ✅ done, now with a trained AI detector (YOLO) |
| 5. Personal collection, multiple users, sharing, `scan` | ✅ done |
| Code review fixes | ✅ all must-fix and should-fix items done |
| Identification upgrade | ✅ reads the printed code and name, plus a trained layer on top of CLIP |
| 6. Web app (FastAPI + HTML) and phone access | ✅ done (sign-in keys still to set up) |
| Admin dashboard (`/admin`) | ✅ done 2026-11-17 |
| 7. More real photos for the benchmark | ⏳ next |

There are 430 tests, and `mypy` checks every type hint.

---

## Testing the model on a photo you take

1. **Take the photo.** Lay a few cards flat on a table, leave some table visible around them, and avoid strong glare. Touching cards are fine. On an iPhone, HEIC works too.
2. **Get it onto your PC**, for example by email, Google Photos or a USB cable. It usually ends up in your Windows *Downloads* folder.
3. **Run:**
   ```bash
   cd ~/projects/riftbound-card-db
   uv run riftbound-card-db identify /mnt/c/Users/pw192/Downloads/IMG_1234.jpg
   ```
   Your Windows `C:` drive is `/mnt/c/` inside WSL. Use `ls /mnt/c/Users/pw192/Downloads/` to find the file name.
4. **Read the result.** For each card found, it lists the top 3 guesses with scores, says if it's *not sure*, and says **how** it was identified: "read the printed code 'UNL·125/219'", "read the printed name 'Lunar Boon'", or "matched by its picture". It also saves the photo with numbered outlines (green = confident, orange = not sure). Open it with:
   ```bash
   explorer.exe "$(wslpath -w data/identify_result.jpg)"
   ```

`identify` **never changes your collection.** When you want to keep the cards, use `scan` with the same photo (see below).

---

## What happens when you run `update`

`uv run riftbound-card-db update` keeps the catalog and the search index up to date. Run it again when a new set comes out.

1. **Download** (`catalog/fetch.py`)
   - It asks the Riftcodex API for every card and set, 100 per page, in a fixed order.
   - The answers are saved **unchanged** in `data/raw/<time>/`, with a `manifest.json` of fingerprints (sha256).
   - Every later step reads this folder, not the API, so the same folder always gives the same result.
2. **Validate** (`catalog/checks.py` + `catalog/models.py`). It collects **all** problems before stopping:
   - **Files:** fingerprints must match, so hand edits and corruption are caught.
   - **Not empty:** an empty download is an error, because the API is probably down.
   - **Totals:** counts must match the API's totals, which catches missing pages.
   - **Each card:** pydantic checks every field, plus rules like known rarities and no negative stats.
   - **Whole download:** ids must be unique, and every card's set must exist.
   - **Duplicates:** stale duplicate records are dropped, following a documented rule (131 Vendetta cards).
3. **Build** (`catalog/build.py`)
   - It writes `data/catalog.db` into a temporary file, then swaps it in, so a crash never leaves half a database.
   - It **refuses** a catalog more than 10% smaller than the current one (a broken download must not replace a good catalog), unless you add `--allow-shrink`.
4. **Images** (`catalog/images.py`): it downloads only *new* card pictures, shrunk to 520 px JPEGs.
5. **Index** (`vision/embed.py` + `vision/index.py`)
   - CLIP turns each new picture into 512 numbers. Existing pictures reuse their saved numbers.
   - The index remembers which catalog it belongs to, so an outdated index is refused rather than used.

If anything goes wrong, you get `ERROR: …` plus a `Suggested fix: …`, and the old data is kept.

---

## What happens when you run `identify` or `scan`

```
photo ─► load_photo ─► AI detector ─► one flat image per card ─► code? ─► name? ─► picture (CLIP + layer)
                                                                                       │
            identify: print guesses + save outlined photo  ◄───────────────────────────┤
            scan:     you confirm each card ─► save to your collection  ◄──────────────┘
```

1. **Load the photo** (`collection/scan.py: load_photo`). It reads JPG, PNG or HEIC and applies the phone's "rotate me" note, so sideways photos come out the right way up.
2. **Find the cards** (`vision/ai_detect.py`)
   - The trained **YOLO** model looks at the photo, shrunk to 640 px, and draws a tilted rectangle around each card it's at least 50% sure about.
   - Each rectangle is then "un-tilted" (`flatten` in `vision/detect.py`) into an upright 372 × 520 picture of the card.
3. **Identify each card,** in the agreed order (`collection/scan.py`):
   1. **The printed code** (`vision/read_text.py`). If the card is big enough in the photo, a sharp 3× crop of its bottom-left corner is read with OCR. A code like `UNL·125/219` names the card exactly. On your phone photo, all 5 cards were identified this way.
   2. **The printed name.** If the code can't be read (blurry, or too small), the title is read and matched forgivingly to catalog names. Only cards with that name stay as candidates.
   3. **The picture** (`vision/identify.py`). This is always computed: as the fallback, and to rank printings that share a code or name.
      - Each card is tried four ways round.
      - CLIP turns it into 512 numbers, and the trained identification layer re-maps them.
      - The official picture with the closest numbers wins.
      - A best score below **0.50** means "not sure, please check". (That's 0.80 without the layer, because the layer changes the scale.)
4. **`identify` stops here:** it prints the top 3 guesses and saves the outlined photo. **`scan` continues:**
5. **Review** (`review_interactively`). For each card you press:
   - **Enter** to accept the best guess,
   - **a number** to pick another guess or printing,
   - **s** to skip,
   - **or type part of a name** to search the catalog.

   With `--auto`, confident matches are accepted. Unsure cards, and cards whose picture is shared by several printings (like normal and Metal), are skipped, because only a person can tell those apart.
6. **Save** (`save_reviewed_scan` → `collection/db.py: save_scan`)
   - It checks you're allowed to change this collection.
   - It keeps one copy of the photo.
   - It checks every chosen card id really exists in the catalog.
   - Then, in **one transaction**, it records the scan (what the app guessed, what you chose, who scanned) and adds the cards.

   Nothing is saved before this step, and Ctrl+C cancels cleanly.

---

## The other commands

| Command | What it does |
|---|---|
| `collection` | Lists a collection (`--owner NAME` for someone who shared theirs with you). |
| `remove NAME_OR_ID [--count N]` | Removes copies of a card, e.g. one added by mistake. If a name matches several cards, it lists them with their ids. |
| `user list` / `user add NAME` | Lists users, or adds one. |
| `share NAME --level view\|edit\|none` | Lets someone see or change your collection, or removes their access. |
| `evaluate` | The accuracy benchmark on simulated photos, for both detectors (about 2 minutes). |
| `evaluate-real` | Accuracy on real photos with known answers (`data/real_photos/`). |
| `train-detector [--install]` | Re-trains the YOLO card finder (about 2 hours). It only replaces the model in use with `--install`. |
| `train-identifier [--install] [--with-scans]` | Re-trains the identification layer on top of CLIP (about 7 minutes). Same `--install` rule. `--with-scans` also learns from confirmed scan crops. |
| `figures` | Redraws the admin page's charts from saved results into `data/figures/`. |
| `check-sets` | Asks the Riftcodex API whether it lists a set the catalog lacks. |
| `user admin NAME` | Makes a user an admin (can open `/admin`). |

**Multiple users** are built in from the start:
- every collection belongs to a user;
- collections are private until shared;
- every read and write goes through one permission check in `collection/db.py`.

There are no passwords yet: `--user` says who you are, until the web app adds logins.

---

## What happens when the admin presses "Retrain identification"

1. **The form.** The button posts `kind=train-identifier` to `POST /admin/jobs` (`web/routes/admin.py`). Only an admin gets past `AdminUser`; anyone else sees the 404 page.
2. **The job.** `admin/jobs.py::start_job` refuses if another job is running (the message names it). Otherwise it makes `data/admin_jobs/<id>/` with `job.json` and `plan.json` (the fixed list of CLI steps for this kind, from `JOB_KINDS`), then starts `admin/runner.py` as a separate process. The page redirects to `/admin`, which refreshes every 5 seconds while a job runs and shows `log.txt`.
3. **The runner.** It lowers its own priority (`os.nice(10)`) so scanning stays quick, then runs each step as `python -m riftbound_card_db.cli ...`, in order, appending to `log.txt`, and stops at the first failing step. It writes `exit_code` and `finished_at` into `job.json`.
4. **Step 1, train.** `train-identifier` simulates photos of every card, trains the layer on frozen CLIP vectors, and saves the candidate to `data/identifier_runs/`. It does not touch `models/`. The "Retrain identification with scans" button (`train-identifier-scans`) runs `train-identifier --with-scans` instead, which also learns from the training half of the confirmed scans (`admin/scan_data.py`: split by photo; scans of the labelled real photos are left out, because those are the test set). Everything after this step is the same.
5. **Steps 2 and 3, evaluate twice.** `evaluate-real` runs once on the model in use (writing `installed.json` into the job folder) and once with `--head <candidate>` (writing `candidate.json`). Each file records the photos and scans scored, the results, and the sha256 of the model files.
6. **Step 4, figures.** `figures` redraws the PNGs in `data/figures/`, including the new-vs-in-use chart. The job is still running during this step, so that chart is drawn from this job's own comparison (its id is in the title), never an older job's. A figure with missing input says why it was skipped.
7. **The comparison.** `admin/compare.py::compare` reads the two JSON files into rows (cards found, false finds, names right, held-out scans right). Cards found counts at most each photo's own cards; anything beyond is a false find, where fewer is better. `no_loss` is true only if the new model is at least as good on every row and both runs scored the same totals.
8. **The Install gate.** The Install button is shown only when `no_loss` is true. `POST /admin/install` calls `install_candidate`, which refuses if a job is running, the job is not a finished training job, the comparison shows a loss, the models in use changed since the comparison (stale), or the candidate file no longer matches its recorded hash. Otherwise it copies the file to a temporary name, checks the hash, renames it into place, and tells the scanner to `reload()` so the web app uses it without a restart. The admin must still commit the file under `models/` by hand.

---

## Results so far

| | Result |
|---|---|
| Real photos (`evaluate-real`): your phone photo + an online image of 18 foil cards | **22/22 names right** (was 14/22 before reading text and the layer) |
| Your phone photo `IMG_9360.jpeg` | 5/5, every card read from its printed code |
| Single simulated cards: right printing ranked first | 98.0% (was 96.3%; target ≥ 90%) |
| Single simulated cards: right card name ranked first | 99.7% |
| Realistic simulated photos, AI detector: cards found / found and identified | 100% / 99.0% |
| Same photos, old classic detector | 25.5% found |
| Time per photo on CPU | about 0.7 s once the models are loaded |

The simulated numbers flatter both trained models, because they learned from the same simulator. The real-photo set is still small (22 cards), and the online image helped shape the foil and tiny-card training. Step 7 adds more real photos for a fairer number.

---

## What changed since the first version of this walkthrough

- **Detection became AI.** The first real photo showed that the outline-based detector merges touching cards and gets confused by clutter. A YOLO model trained on simulated photos replaced it as the default, and the old one is still available with `--detector classic`.
- **The simulator became realistic:** playmats, wood, clutter, touching cards and rounded corners. It's used both for training and for a fairer benchmark.
- **The code was rewritten for readability** with no change in behaviour, checked byte for byte. Dense one-liners became step-by-step code with comments.
- **An independent code review** found 1 must-fix and 7 should-fix issues, all now fixed and tested. Most important: an empty download from the API could have replaced your whole catalog, and now it can't.
- **The collection database** reached schema version 2 (it records who made each scan), through the first real migration.
- **Identification got three layers of evidence.** An online image of 18 small foil cards got only 9/17 names right. Now cards are identified from their printed code first, then their printed name (both read by OCR), then their picture. A small layer trained on top of CLIP, with simulated foil and tiny cards, fixed most of the picture-only misses. Real photos went from 14/22 to 22/22.

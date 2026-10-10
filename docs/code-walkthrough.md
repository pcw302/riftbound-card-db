# Code walkthrough: what happens when you run each command

Updated 2026-10-11. This document follows the program **command by command**: what you type, and what the code does, step by step. For a reference organised **file by file**, see [`code-guide.md`](code-guide.md). For the databases, see [`database-schema.md`](database-schema.md).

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
| 6. Web app (FastAPI + HTML) and phone access | ⏳ next (plan ready) |
| 7. Real-photo benchmark | ⏳ after the app |

There are 114 tests (about 25 seconds), and `mypy` checks every type hint.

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
4. **Read the result.** For each card found, it lists the top 3 guesses with scores and says if it's *not sure*. It also saves the photo with numbered outlines (green = confident, orange = not sure). Open it with:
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
photo ─► load_photo ─► AI detector ─► one flat image per card ─► identify (CLIP) ─► top-3 guesses
                                                                                       │
            identify: print guesses + save outlined photo  ◄───────────────────────────┤
            scan:     you confirm each card ─► save to your collection  ◄──────────────┘
```

1. **Load the photo** (`collection/scan.py: load_photo`). It reads JPG, PNG or HEIC and applies the phone's "rotate me" note, so sideways photos come out the right way up.
2. **Find the cards** (`vision/ai_detect.py`)
   - The trained **YOLO** model looks at the photo, shrunk to 640 px, and draws a tilted rectangle around each card it's at least 50% sure about.
   - Each rectangle is then "un-tilted" (`flatten` in `vision/detect.py`) into an upright 372 × 520 picture of the card.
3. **Identify each card** (`vision/identify.py`)
   - Each card picture is tried four ways round (0°, 90°, 180°, 270°), because you might have photographed it upside down, and battlefields are sideways.
   - CLIP turns each version into 512 numbers, and the index finds the official pictures with the most similar numbers.
   - Upright views are only compared with normal cards, and sideways views only with battlefields. The best rotation wins.
   - A best score below **0.80** means "not sure, please check".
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
| `train-detector [--install]` | Re-trains the YOLO card finder (about 2 hours). It only replaces the model in use with `--install`. |

**Multiple users** are built in from the start:
- every collection belongs to a user;
- collections are private until shared;
- every read and write goes through one permission check in `collection/db.py`.

There are no passwords yet: `--user` says who you are, until the web app adds logins.

---

## Results so far

| | Result |
|---|---|
| Your real photo `IMG_9360.jpeg` (5 cards, two touching, a mouse and wood at the edges) | **5 of 5 found and identified correctly,** scores 0.90–0.95 |
| Single simulated cards: right printing ranked first | 96.3% (target ≥ 90%) |
| Single simulated cards: right card name ranked first | 98.3% |
| Realistic simulated photos, AI detector: cards found / found and identified | 100% / 98.4% |
| Same photos, old classic detector | 25.5% found |
| Time per photo on CPU | about 0.7 s once the models are loaded |

The simulated numbers flatter the AI detector, because it trained on photos from the same simulator. Real photos are the true test, which is why step 7 adds a benchmark of about 20 real photos.

---

## What changed since the first version of this walkthrough

- **Detection became AI.** The first real photo showed that the outline-based detector merges touching cards and gets confused by clutter. A YOLO model trained on simulated photos replaced it as the default, and the old one is still available with `--detector classic`.
- **The simulator became realistic:** playmats, wood, clutter, touching cards and rounded corners. It's used both for training and for a fairer benchmark.
- **The code was rewritten for readability** with no change in behaviour, checked byte for byte. Dense one-liners became step-by-step code with comments.
- **An independent code review** found 1 must-fix and 7 should-fix issues, all now fixed and tested. Most important: an empty download from the API could have replaced your whole catalog, and now it can't.
- **The collection database** reached schema version 2 (it records who made each scan), through the first real migration.

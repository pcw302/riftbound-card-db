# Riftbound Card DB

Photograph your Riftbound cards and the app identifies each one and adds it to your personal collection.

**Status:** steps 1–5 of 7 are done. `update` downloads every official card from the [Riftcodex API](https://api.riftcodex.com/docs), validates the data, builds a local SQLite catalog, downloads the card images, and builds the image-search index used to recognise cards. `scan` finds and identifies every card in a photo, lets you confirm each one, and adds them to your personal collection. `evaluate` measures how accurately it works. The web app comes next (see [Roadmap](#roadmap)).

## Quickstart

Requirements: [uv](https://docs.astral.sh/uv/getting-started/installation/) (it installs the correct Python for you).

```bash
git clone https://github.com/pcw302/riftbound-card-db.git
cd riftbound-card-db
uv sync                                   # create the virtual environment
uv run riftbound-card-db update           # catalog + card images + search index
```

The first run takes about 1–2 minutes. It downloads about 1,170 card images (75 MB) and the CLIP model (about 580 MB, cached in `~/.cache/huggingface`). Later runs only process new cards and take about 15 s.

No API key is needed. If the API is down or you're offline, use the copy of the data committed in `data/snapshot/`:

```bash
uv run riftbound-card-db update --source snapshot --catalog-only
```

`--catalog-only` skips the image and model downloads, which need the internet.

Scan a photo and see your collection:

```bash
uv run riftbound-card-db scan /mnt/c/Users/<you>/Downloads/cards.jpg   # a photo from Windows, seen from WSL
uv run riftbound-card-db collection
```

Run the tests with `uv run pytest` (no network or model download needed), and check type hints with `uv run mypy`.

## Commands

| Command | What it does |
|---|---|
| `update [--source api\|snapshot] [--catalog-only]` | `fetch` → `build` → `index`, in one step. Run it again whenever a new set is released. |
| `fetch` | Downloads cards and sets into `data/raw/<UTC timestamp>/`, with a `manifest.json` of SHA-256 checksums. |
| `validate [--raw DIR]` | Checks a download (default: the newest one) and prints every problem it finds. |
| `build [--raw DIR]` | Validates, then rebuilds `data/catalog.db` from scratch. |
| `index` | Downloads missing card images into `data/images/` and updates the search index in `data/index/`. |
| `scan PHOTO [--auto] [--detector ai\|classic] [--user U] [--owner O]` | Finds and identifies the cards in a JPG, PNG or HEIC photo, asks you to confirm each one, and adds them to a collection. With `--auto`, confident matches are added and unsure ones skipped. |
| `identify PHOTO [--detector ai\|classic] [--output FILE]` | Tests the recognition on a photo: lists the top 3 guesses for every card found and saves the photo with numbered outlines (`data/identify_result.jpg`). Adds nothing to a collection. |
| `collection [--user U] [--owner O]` | Lists a collection. |
| `remove CARD [--count N] [--user U] [--owner O]` | Removes copies of a card, e.g. one added by mistake. `CARD` is part of its name or its card id. |
| `user list` / `user add NAME` | Lists users, or adds one. |
| `share VIEWER [--level view\|edit\|none] [--user OWNER]` | Lets another user see or edit your collection; `none` removes access. |
| `evaluate [--samples N] [--photos N] [--seed S]` | Measures accuracy on simulated photos, for both detectors (about 2 minutes). Results are saved in `data/benchmarks/`. |
| `train-detector [--photos N] [--epochs N] [--seed S]` | Re-trains the AI card detector from simulated photos (about 2 hours on CPU). Only needed if you change the simulator. |

## How the data is validated

Every run checks the data. If there's an error, it prints **all** the problems, each with a suggested fix, and exits with code 1 **without touching the existing database**.

- **Files:** every raw file must match the checksum in its manifest, so edited or corrupted downloads are rejected.
- **Each card:** required fields and types, plus known values for rarity, type, supertype, domain and orientation. No negative stats, and image URLs must use https.
- **The whole download:** the number of items must equal the API's reported total (catches missing pages), ids must be unique, and every card's set must exist.
- **Warnings** don't stop the build: a set's listed card count that doesn't match, or stale duplicates being removed (see below).

**Documented data choice:** the API lists some cards twice under the same `riftbound_id`. When one copy has a TCGplayer id and the other doesn't, the copy without one is a stale duplicate and is dropped (131 Vendetta cards as of 2026-10). Pairs that both have TCGplayer ids are real separate products, such as a normal and a "(Metal)" printing, and are both kept.

## How cards are found in a photo

Cards are found by a small **AI object detector**, YOLO11n-OBB ("oriented bounding box"). It looks at the whole photo and draws a tilted rectangle around every card it recognises. Each rectangle is then flattened into an upright 372×520 image of the card, ready to be identified.

**Why AI and not plain outline-finding:** the first version traced outlines with OpenCV. The first real photo showed its weakness:
- two touching cards merged into one shape;
- clutter at the photo's edge (a mouse, a wooden table) confused it.

The trained model has learned what a card looks like, so it separates touching cards. On that photo it found all 5 cards, where the outline method found 3.

**How it was trained** (`uv run riftbound-card-db train-detector`, about 2 hours on CPU):
- **Starting point:** weights pretrained on aerial photos, where the model already learned to find tilted objects such as ships and planes.
- **Training photos:** 1,200 simulated photos plus 200 for checking. Each has 2–8 real card images placed on playmats, wood or light tables, sometimes touching or overlapping, with clutter, glare and blur. Every card's corners are known exactly, so no hand-labelling is needed.
- **Training:** 30 passes over the photos (seed 0). The trained model is committed as `models/card_detector.pt`, so nobody else has to train it.
- **License:** the model comes from the `ultralytics` package, which is AGPL-3.0 licensed. That's fine for this project, but it restricts closed-source commercial use.

The original outline detector is still available with `scan --detector classic`, and `evaluate` compares the two.

**Photo tips:** leave some table visible around the cards, avoid strong glare, and avoid stacking cards on top of each other.

## How cards are recognised

A pretrained AI image model, [CLIP](https://github.com/mlfoundations/open_clip) (ViT-B-32), turns each official card image into a list of 512 numbers (an *embedding*). Cards that look alike get similar embeddings. To identify a photographed card, we embed the photo the same way and pick the official image whose embedding is closest (highest cosine similarity).

- **No training is needed.** A new set only requires embedding its new images, which `update` does automatically.
- **Whole card, not the middle:** images are padded to a square before embedding. CLIP's standard preprocessing would otherwise crop the middle square and cut off the card's name and text.
- **Shared images:** some card records share one image, such as a card and its "(Metal)" printing. The index stores each image once, together with every card id that uses it.
- **Out-of-date index:** the index records which catalog it was built from. If the catalog changes, the index is refused until `update` rebuilds it.

**Rotation:** the app can't know which way up a card was photographed. Each crop is compared at 0°, 90°, 180° and 270°, and the best match wins. Upright and upside-down views are only compared with portrait cards, and sideways views only with landscape battlefields. The benchmark showed this rule was needed.

## Accuracy

We don't have labelled photos of real cards yet, so `evaluate` creates them. Each official image is distorted the way a phone photo would be:
- perspective, as if the phone isn't held flat;
- slightly wrong corners, as a card detector would produce;
- upside-down cards, and battlefields turned on their side;
- dim or coloured light and shadows;
- glare, blur and noise;
- low resolution and JPEG compression.

All randomness comes from one seed, so the same seed gives identical images and identical results.

Result for `uv run riftbound-card-db evaluate` (300 photos, seed 0):

| Measure | Result | Target |
|---|---|---|
| Right printing ranked 1st | 96.3% | ≥ 90% ✅ |
| Right printing in the top 3 | 98.7% | ≥ 98% ✅ |
| Right card name ranked 1st | 98.3% | — |
| Time per card (CPU) | 0.14 s | ≤ 1 s ✅ |
| Wrong-name matches flagged for confirmation | 100% | — |

Most mistakes pick the right card but the wrong printing, such as Signature vs Overnumbered, which share the same artwork.

**Whole photos** (detection + identification): 40 realistic simulated photos (seed 0) with 192 cards on playmats, wood or light tables, including touching cards and clutter. A card only counts as found if the detected outline overlaps the real card by at least 70% (IoU ≥ 0.7):

| Measure | Classic (outlines) | AI detector | Target |
|---|---|---|---|
| Cards found | 25.5% | 100% | ≥ 95% |
| Cards touching another card that were found | 3.6% | 100% | — |
| False detections | 19 | 0 | — |
| Cards found and identified as the exact printing | 25.0% | 98.4% | — |
| Time per photo (CPU) | 0.34 s | 0.66 s | ≤ 5 s |

**How to read this:**
- **The AI numbers are optimistic:** these photos come from the same simulator the AI detector was trained on, just with a different seed.
- **The classic detector's collapse is real:** it scored about 95% on the earlier, simpler simulated photos, which had no playmats, clutter or touching cards.
- **Real photos are the true test:** on the first one (`IMG_9360`: 5 cards, two of them touching, with a mouse and wood at the edges), the AI detector found and correctly identified all 5, each scoring 0.90 or higher. The classic detector found 3.
- **Next:** step 7 measures accuracy on more real photos.

**Confirmation threshold:** matches scoring below **0.80** are flagged ("please confirm"). In the benchmark, every match with the wrong card name scored below 0.80, at the cost of also flagging 24% of correct matches. The full threshold table is printed by `evaluate`.

## Your collection

`data/collection.db` holds users, their collections, sharing permissions and a history of every scan. It is separate from the card catalog, so `update` can never erase anyone's cards. See [docs/database-schema.md](docs/database-schema.md) for a map of both databases.

- **Reviewing a scan:** for each card, press Enter to accept the best guess, type a number to pick another guess or printing, `s` to skip, or part of a name to search the catalog.
- **Nothing is saved until the review is finished,** and Ctrl+C cancels the whole scan.
- **Every scan is kept:** a copy of the photo (in `data/scans/`), what the app guessed, and what you chose. This is real labelled data for measuring accuracy later.
- **Built for several users:**
  - Every collection belongs to a user; the first user, `me`, is created automatically.
  - Collections are private unless the owner shares them with another user, as `view` or `edit`.
  - Until there are logins, `--user` says who is using the program.
- **Schema versions:** the database records its schema version. Future changes add an upgrade step, so existing collections are kept.

## Reproducibility

Raw downloads are never modified, and `build` reads only from them. Building twice from the same folder gives identical tables (this is tested). `build_info` in the database records which download built it.

## Roadmap

1. ~~Card catalog pipeline~~
2. ~~Download card images and build an image-embedding index (CLIP)~~
3. ~~Identify a single cropped card photo, plus an automated accuracy benchmark~~
4. ~~Find several cards in one photo (OpenCV)~~
5. ~~Personal collection database and a `scan` command~~
6. Streamlit web app: take a photo, confirm the matches, browse your collection
7. Benchmark on real photos

# Riftbound Card DB

Photograph your Riftbound cards and the app identifies each one and adds it to your personal collection.

**Live site:** https://riftdex.tailfeaf7c.ts.net (sign in with Google). It runs on our own computer, so it is only up while that computer is on ([docs/hosting-plan.md](docs/hosting-plan.md)).

![The whole pipeline: build the card catalog, then scan photos into a collection](docs/diagrams/1-overview.png)

## What it does

- **Scan:** take one photo of several cards. Each card is found, identified from its printed code, its printed name or its picture, and shown to you to confirm before it's saved.
- **Collection:** browse and filter your cards, with Normal and Foil copies and what they're worth (TCGplayer prices). You can also add a list, a CSV or a whole set at once.
- **Cards:** search every card in the catalog (1,555 printings in 9 sets on 2026-12-15) and see how many of each you own.
- **Share and trade:** let another player view or edit your collection, and trade cards with the people who share with you.
- **Decks:** build a deck, check it against the official constructed rules and ban list, and see which cards you're missing and what they cost.
- **Admin dashboard** (`/admin`, admins only): accuracy statistics and figures, background jobs, and retraining with a check that a new model isn't worse before it can be installed.

**What is automated:** one command (`update`) downloads every official card, validates the data, rebuilds the catalog, downloads the card pictures, updates the image-search index and fetches prices. Run it again whenever a set is released. After that, a person only takes the photo and confirms the matches.

**Status (2026-12-15):** finished and live. See [Limits](#limits) for what to expect from it.

## Quickstart

Requirements: [uv](https://docs.astral.sh/uv/getting-started/installation/) (it installs the correct Python for you). We run it on Linux (WSL).

```bash
git clone https://github.com/pcw302/riftbound-card-db.git
cd riftbound-card-db
uv sync                                   # create the virtual environment
uv run riftbound-card-db update           # catalog + card images + search index + prices
uv run riftbound-card-db web --no-login --user me   # the web app, on http://localhost:8000
```

No API key or Google account is needed: `--no-login` runs the web app for this computer only, signed in as `me`. Signing in with Google needs a one-time setup ([docs/google-login.md](docs/google-login.md)).

The first `update` downloads about 1,400 card images (90 MB) and the CLIP model (about 580 MB, cached in `~/.cache/huggingface`). On a new copy with CLIP already cached it took 100 s (2026-12-15). Later runs only process new cards.

**To try it without any cards,** add four made-up players with collections, then look at the Shared tab:

```bash
uv run riftbound-card-db demo-users --user me
```

**Or scan from the command line:**

```bash
uv run riftbound-card-db scan /mnt/c/Users/<you>/Downloads/cards.jpg --user me   # a photo from Windows, seen from WSL
uv run riftbound-card-db collection --user me
```

Commands that use a collection always need `--user NAME`, so they never act on the wrong person's cards by accident. A new database starts with one user, `me`; `user list` shows the names.

**If the card API can't be reached,** `update` stops with a message and changes nothing. Use the copy of the data committed in `data/snapshot/` instead (from 2026-10-10: 1,315 cards in 8 sets, without Radiance):

```bash
uv run riftbound-card-db update --source snapshot                  # still downloads the card images
uv run riftbound-card-db update --source snapshot --catalog-only   # fully offline: catalog only, no scanning
```

Run the tests with `uv run pytest` (708 tests; no network or model download needed), and check type hints with `uv run mypy`.

## Did it meet its goals?

Measured on 2026-12-15 with the commands shown, on a desktop PC without a GPU. Details are in [Accuracy](#accuracy).

| Goal | Target | Result | How to check |
|---|---|---|---|
| Right printing ranked first (simulated photos) | ≥ 90% | **98.7%** | `evaluate` |
| Right printing in the top 3 (simulated photos) | ≥ 98% | **100%** | `evaluate` |
| Cards found in a photo of several (simulated) | ≥ 95% | **100%** | `evaluate` |
| Time to identify one card | ≤ 1 s | **0.08 s** | `evaluate` |
| Time to find the cards in a photo | ≤ 5 s | **0.48 s** | `evaluate` |
| Names right on labelled real photos | — | **22 of 22** (2 photos) | `evaluate-real` (needs your own labelled photos) |
| First guess has the right name, on photos people scanned and saved | — | **34 of 38** (11 photos) | counted from the saved scans |
| Bad or missing data stops the run with a suggested fix | always | tested | `pytest` |
| The same data gives the same catalog | always | tested | `pytest` |

## Commands

| Command | What it does |
|---|---|
| `update [--source api\|supplement\|snapshot] [--catalog-only]` | `fetch` → `build` → `index`, in one step. Run it again whenever a new set is released. |
| `fetch` | Downloads cards and sets into `data/raw/<UTC timestamp>/`, with a `manifest.json` of SHA-256 checksums. |
| `validate [--raw DIR]` | Checks a download (default: the newest one) and prints every problem it finds. |
| `build [--raw DIR]` | Validates, then rebuilds `data/catalog.db` from scratch. |
| `check-sets` | Asks the Riftcodex API which sets it lists and says if the catalog lacks any (for example a new release). Changes nothing; run `update` to add them. |
| `index` | Downloads missing card images into `data/images/`, makes small copies for the card grids in `data/thumbs/`, and updates the search index in `data/index/`. |
| `scan PHOTO [--auto] [--foil] [--detector ai\|classic] --user U [--owner O]` | Finds and identifies the cards in a JPG, PNG or HEIC photo, asks you to confirm each one, and adds them to a collection. With `--auto`, confident matches are added and unsure ones skipped. Cards only printed in foil are saved as foil; `--foil` marks every card in the photo as foil. |
| `identify PHOTO [--detector ai\|classic] [--no-text] [--output FILE]` | Tests the recognition on a photo: lists the top 3 guesses for every card found, says how each was identified, and saves the photo with numbered outlines (`data/identify_result.jpg`). Adds nothing to a collection. `--no-text` uses the picture only. |
| `collection --user U [--owner O]` | Lists a collection, with foil copies and (once `prices` has run) its estimated value. |
| `import FILE [--auto] [--dry-run] --user U [--owner O]` | Adds a list of cards you already own: a `.txt` with one card per line (`3x Jinx - Loose Cannon`, `OGN-202 foil`) or a `.csv` (such as the TCGplayer app's export). Shows what each line matched (exact, to check, not found) and asks before adding; `--auto` adds exact matches only, `--dry-run` only shows. In the web app: Scan → *Add a list or a CSV file* (`/add`), which can also fill in a whole set with a Normal and Foil box per card. Settings → *Recent imports* undoes an import for a day. |
| `remove CARD [--count N] [--foil] --user U [--owner O]` | Removes copies of a card, e.g. one added by mistake. `CARD` is part of its name or its card id; `--foil` removes foil copies. |
| `user list` / `user add NAME` / `user email NAME EMAIL` | Lists users, adds one, or lets the Google account with that email sign in to the web app as `NAME` (e.g. `user email me you@gmail.com` keeps your existing collection). |
| `prices` | Downloads today's TCGplayer market prices (from tcgcsv.com, about 1 s) into `data/prices.db`. `update` also runs it (`--no-prices` skips it). The web app and `collection` then show what each card and the whole collection is worth. When the card catalog has no TCGplayer id for a card, `prices` finds it from the card's set and printed number, and lists any card it can't match. |
| `backup [--to DIR]` | Copies `data/collection.db` (everyone's collections, never rebuilt) to `data/backups/collection-<UTC time>.db`, safely even while the web app runs. With `--to DIR` (a folder off this computer), it also copies the new scan photos (`data/scans/`, and `data/uploads/` while `KEEP_UPLOADS=true`) into `DIR/scans` and `DIR/uploads`. |
| `web [--port N] [--no-login --user U]` | Starts the web app at <http://localhost:8000>. People sign in with Google; set it up once with [docs/google-login.md](docs/google-login.md). `--no-login` is for trying the app on this computer only, without Google keys: no sign-in, everyone starts as `--user` (required with `--no-login`), and Settings can switch to another user to try sharing. |
| `share VIEWER [--level view\|edit\|none] --user OWNER` | Lets another user see or edit your collection; `none` removes access. |
| `key-cards --user U [--owner O] [--min-price N]` | Lists the expensive cards in a collection: card names whose cheapest printing and finish costs $10 or more. Any printing counts. |
| `deck list\|show ID\|import FILE\|export ID\|code ID\|bans --user U [--name N]` | Saved decks (the web app's **Decks** tab is the main way in): list your decks with whether they're legal and what finishing them costs you, show one (cards, owned/missing, rule problems), import a decklist file, a deck code or a Piltover Archive link as a new deck, print a deck as a decklist or as a deck code, or check the ban list (`src/riftbound_card_db/decks/banned.json`) against the catalog. |
| `demo-users --user U [--remove]` | Adds four fake users (`demo-ana`, `demo-ben`, `demo-cleo`, `demo-dev`) with seeded random collections that share with you by view, edit, not at all, and an empty collection, to try sharing. `--remove` deletes every `demo-` user with their cards and shares. |
| `evaluate [--samples N] [--photos N] [--seed S]` | Measures accuracy on simulated photos, for both detectors (about 2 minutes). Results are saved in `data/benchmarks/`. |
| `figures` | Redraws the admin page's charts (accuracy over time, and the new model vs the one in use) from saved results into `data/figures/`; prints one line per figure, `written` or `skipped: <reason>`. |
| `evaluate-real [--no-text]` | Measures accuracy on real photos with known answers, in `data/real_photos/` (gitignored; see `vision/evaluate_real.py` for the `labels.json` format). |
| `train-detector [--photos N] [--epochs N] [--seed S] [--install]` | Re-trains the AI card detector from simulated photos (about 2 hours on CPU). It only replaces the detector in use with `--install`. |
| `train-identifier [--photos-per-card N] [--epochs N] [--seed S] [--install]` | Re-trains the identification layer on top of CLIP (about 7 minutes). It only replaces the layer in use with `--install`. |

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

Each card found in the photo is identified from three sources of evidence, tried in this order. The order was agreed on purpose: the most reliable comes first.

1. **Its printed code.** Every card prints a collector code in its bottom-left corner, for example `UNL · 125/219` (set, number, cards in the set).
   - It equals the catalog's `riftbound_id` (`unl-125-219`), so reading it identifies the card exactly.
   - The `/219` doubles as a check, because a misread code almost never exists.
   - A `P` after the code marks a promo printing, which is then offered first.
   - The text is read by [RapidOCR](https://github.com/RapidAI/RapidOCR), which installs with uv, works offline and runs on CPU, from a sharper 3× crop of the card.
   - The code is tiny, so it's only tried when the card is at least 500 px tall in the photo, as in a phone photo of a few cards.
2. **Its printed name,** which is much bigger than the code, so it can still be read on blurry or low-resolution photos.
   - The text is matched forgivingly to catalog names: "Ava Achjever" still matches "Ava Achiever".
   - Short fragments must match a name exactly, so a scrap like "hunr" can't match "Hunter" by accident.
   - When several printings share the name, the picture match decides their order.
3. **Its picture.** A pretrained AI image model, [CLIP](https://github.com/mlfoundations/open_clip) (ViT-B-32), turns the card into 512 numbers (an *embedding*). The official picture with the closest numbers wins.
   - A small **identification layer**, trained by us, re-maps CLIP's numbers to suit card photos. See below.
   - Images are padded to a square first, because CLIP would otherwise crop off the card's name and text.
   - Each crop is compared at 0°, 90°, 180° and 270°. Upright views are only compared with normal cards and sideways views only with battlefields.
   - Some card records share one picture, such as a normal and a "(Metal)" printing. The index stores each picture once with every card id that uses it, and the app lets you choose between them.
   - The index records which catalog it was built from, and is refused if that catalog changes.

`identify` and `scan` say which source decided each card. `--no-text` switches the first two off.

### The identification layer
CLIP was trained on general internet images, and on blurry or foil cards its numbers drift toward a few "average-looking" cards. The layer is a 512 × 512 matrix applied to CLIP's numbers. CLIP itself is unchanged.
- **Starting point:** the layer starts as "change nothing", then is trained (`train-identifier`, about 7 minutes) so that a simulated photo of a card lands next to that card's official picture, among all 1,171 (the catalog when it was trained, 2026-10).
- **Training photos:** normal, foil-shine and tiny, blurry ones, so the layer learns from the kinds of photo where CLIP struggled.
- **Held-out cards:** 15% of cards are never trained on, to check that the layer also works on cards it hasn't seen, as with a new set. On those cards, the right picture ranked first goes from **78.6% to 90.0%**, and on foil or tiny photos from **60.6% to 82.9%**.
- **The file:** `models/identify_head.npy` (1 MB), applied with NumPy, so using it doesn't need PyTorch. Without the file, plain CLIP is used.

## Accuracy

We only have a few labelled photos of real cards, so `evaluate` creates more. Each official image is distorted the way a phone photo would be:
- perspective, as if the phone isn't held flat;
- slightly wrong corners, as a card detector would produce;
- upside-down cards, and battlefields turned on their side;
- dim or coloured light and shadows;
- glare, blur and noise;
- low resolution and JPEG compression.

All randomness comes from one seed, so the same seed gives identical images and identical results.

Result for `uv run riftbound-card-db evaluate` (300 photos, seed 0):

| Measure | Plain CLIP (2026-10) | With our layer (2026-10) | Now (2026-12-15) | Target |
|---|---|---|---|---|
| Right printing ranked 1st | 96.3% | 98.0% | **98.7%** | ≥ 90% ✅ |
| Right printing in the top 3 | 98.7% | 100% | **100%** | ≥ 98% ✅ |
| Right card name ranked 1st | 98.3% | 99.7% | **100%** | — |
| Time per card (CPU) | — | 0.15 s | **0.08 s** | ≤ 1 s ✅ |

The October columns used the catalog of that time (8 sets, before Radiance), so compare them with each other; "Now" uses today's 9 sets and a faster computer. These simulated crops are judged on the picture alone; the printed code and name are only read in whole-photo scans.

Most mistakes pick the right card but the wrong printing, such as Signature vs Overnumbered, which share the same artwork.

**Whole photos** (detection + identification): 40 realistic simulated photos (seed 0) with 191 cards on playmats, wood or light tables, including touching cards and clutter. A card only counts as found if the detected outline overlaps the real card by at least 70% (IoU ≥ 0.7):

| Measure | Classic (outlines) | AI detector | Target |
|---|---|---|---|
| Cards found | 26.7% | 100% | ≥ 95% |
| Cards touching another card that were found | 5.7% | 100% | — |
| False detections | 26 | 0 | — |
| Cards found and identified as the exact printing | 25.1% | 97.4% | — |
| Time per photo (CPU) | 0.36 s | 0.48 s | ≤ 5 s |

**How to read this:**
- **The AI numbers are optimistic:** these photos come from the same simulator the AI detector was trained on, just with a different seed.
- **The classic detector's collapse is real:** it scored about 95% on the earlier, simpler simulated photos, which had no playmats, clutter or touching cards.
- **Real photos are the true test** (see below).

**Real photos** (`evaluate-real`): 2 photos with 22 named cards in `data/real_photos/`.
- `IMG_9360`: a phone photo of 5 cards, two of them touching, with a mouse and wood at the edges.
- An image found online: 18 foil cards, each only about 190 px tall.

| | Cards found | Names right |
|---|---|---|
| CLIP picture only (before) | 23/23 | 14/22 (64%) |
| + reading the printed code and name | 23/23 | 18/22 (82%) |
| + identification layer, picture only | 23/23 | 20/22 (91%) |
| **Code → name → picture with the layer (the default)** | **23/23** | **22/22 (100%)** |

**On the phone photo, every card was identified from its printed code.** Twenty-two cards in two photos is still a small test, and the online image helped shape the foil and tiny-card training, so it flatters the result somewhat. The last row was measured again on 2026-12-15 with the same result.

**Photos from people using the app:** by 2026-12-15, people had scanned and saved 11 photos with 38 confirmed cards. The models in use were never trained on them. The app's first guess, as recorded when each photo was scanned, was the right card name for **34 of 38 (89%)** and the exact printing for 31 of 38 (82%). Photos where no card was found, and scans nobody saved, have no confirmed answer, so they aren't counted. `evaluate-real` also re-scores a fixed share of these cards from the picture alone: 9 of 10 were right on 2026-12-15.

**Confirmation threshold:** a picture match below the threshold is flagged "please check". The layer changes the scale of the scores, so there are two values:
- with the layer: **0.50**. It was chosen in October, when it flagged every wrong-name match in the benchmark and 4% of correct ones. On 2026-12-15 no wrong names were left to flag, and it flagged 3% of correct matches;
- plain CLIP: 0.80.

A card identified from its code is always confident. A card identified from its name is confident when the name was read well (similarity ≥ 0.9). The full threshold table is printed by `evaluate`.

## Your collection

`data/collection.db` holds users, their collections, sharing permissions and a history of every scan. It is separate from the card catalog, so `update` can never erase anyone's cards. See [docs/database-schema.md](docs/database-schema.md) for a map of the databases.

- **Reviewing a scan:** for each card, press Enter to accept the best guess, type a number to pick another guess or printing, `s` to skip, or part of a name to search the catalog.
- **Nothing is saved until the review is finished,** and Ctrl+C cancels the whole scan.
- **Every scan is kept:** a copy of the photo (in `data/scans/`), what the app guessed, and what you chose. This is real labelled data for measuring accuracy later.
- **Built for several users:**
  - Every collection belongs to a user; the first user, `me`, is created automatically.
  - Collections are private unless the owner shares them with another user, as `view` or `edit`.
  - In the web app, people sign in with their Google account (OAuth2 / OpenID Connect), so the app never handles passwords. On the command line, `--user` says who is using the program.
  - A new Google account gets a name made from its email. People can pick their own in **Settings → Account** (3–20 letters, digits, `.`, `_` or `-`; not taken in any capitals, not reserved like `admin` or `demo-…`, and not offensive, checked by a basic word filter in `collection/names.py`).
- **Schema versions:** the database records its schema version. Future changes add an upgrade step, so existing collections are kept.

## Decks

The **Decks** tab builds decks for constructed (1v1 Standard) play and checks them against the official rules: one Legend, a Chosen Champion with the Legend's champion tag, exactly 40 main-deck cards, at most 3 copies of a name (main deck and sideboard together), at most 3 Signature cards, every card inside the Legend's domains, exactly 12 runes, 3 different battlefields, a sideboard of 10 or fewer, and no banned cards. A deck can be saved while it's still illegal, each section counts its cards (`36/39`), and other problems, such as a banned card, are listed with what to do. Every card except runes shows how many copies you own (any printing counts) and how many you're missing, and the deck shows what the missing cards cost at the cheapest printing's TCGplayer price; missing cards without a price are counted, never added as $0. Runes start evenly split over the Legend's domains, and **Calculate Runes** splits them by the deck's power costs instead. Decks are private unless you make them public; public decks appear under **Community**, where anyone can copy them. Decks from other sites come in with one paste: a **deck code** (the format most Riftbound deck sites share, Piltover Archive's), a **Piltover Archive deck link**, a text list, or a Tabletop Simulator list; every deck page gives its deck code back to copy into another site, and its list as text ([docs/deck-import-plan.md](docs/deck-import-plan.md)). If part of an import can't be read (a misspelt line, a card we don't have, a code cut off when copying), the rest is imported and the builder asks you to fix those lines. A new deck starts with a Legend, then one of its champions, then the cards. In the builder, search cards by name or text and narrow them by tag, energy and power (battlefields have their own tab, which opens by itself once the main deck is full); click a card to add it and use − / + under its picture to change the number of copies; right-click (or press and hold on a phone) to add a playset, put it in the sideboard or make it the Chosen Champion. Decks with Neeko, Blending In get a section for her 3 extra Legends. The rules, sources and decisions are in [docs/deck-builder-plan.md](docs/deck-builder-plan.md).

The ban list is a committed file, `src/riftbound_card_db/decks/banned.json` (bans of 2026-11-23). When Riot announces new bans, edit it and run `uv run riftbound-card-db deck bans --user <you>` to check every name.

## Reproducibility

Raw downloads are never modified, and `build` reads only from them. Building twice from the same folder gives identical tables (this is tested). `build_info` in the database records which download built it.

## Limits

- **Real photos are harder than simulated ones.** Most of the accuracy table is measured on simulated photos. On the 11 real photos people have scanned and saved, the first guess had the right name for 34 of 38 cards (89%), which is why the app asks you to confirm each card before saving.
- **Lookalike printings.** The same art printed as Signature and Overnumbered, or as Normal and "(Metal)", can't be told apart from the picture alone, so the app asks you to choose.
- **Radiance comes from a second source.** The newest set (2026-10-23) still isn't in the Riftcodex API, so `update` takes it from [RiftHunt](https://rifthunt.com/api/). When Riftcodex adds it, the ids of collected Radiance cards must be renamed before updating ([docs/radiance-plan.md](docs/radiance-plan.md)).
- **One scan at a time,** 2–4 s for a photo of a few cards. That suits a group of friends, not a large public site.

## More documentation

- [docs/code-guide.md](docs/code-guide.md): every module and how the AI models work. [docs/code-walkthrough.md](docs/code-walkthrough.md): what happens, step by step, for each command.
- [docs/database-schema.md](docs/database-schema.md): the three SQLite databases.
- [docs/diagrams/](docs/diagrams/): the pipelines as slides. [docs/sources.txt](docs/sources.txt): where the data comes from.
- Design decisions: [web app](docs/web-design-plan.md), [prices](docs/price-plan.md), [bulk add](docs/bulk-add-plan.md), [deck builder](docs/deck-builder-plan.md), [deck import](docs/deck-import-plan.md), [admin dashboard](docs/admin-dashboard-plan.md), [hosting](docs/hosting-plan.md).

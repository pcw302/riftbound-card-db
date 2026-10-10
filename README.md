# Riftbound Card DB

Photograph your Riftbound cards and the app identifies each one and adds it to your personal collection.

**Status:** steps 1–3 of 7 are done. `update` downloads every official card from the [Riftcodex API](https://api.riftcodex.com/docs), validates the data, builds a local SQLite catalog, downloads the card images, and builds the image-search index used to recognise cards. A single card photo can be identified and the accuracy is measured (`evaluate`). Finding several cards in one photo, and the app, come next (see [Roadmap](#roadmap)).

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

Run the tests with `uv run pytest` (no network or model download needed), and check type hints with `uv run mypy`.

## Commands

| Command | What it does |
|---|---|
| `update [--source api\|snapshot] [--catalog-only]` | `fetch` → `build` → `index`, in one step. Run it again whenever a new set is released. |
| `fetch` | Downloads cards and sets into `data/raw/<UTC timestamp>/`, with a `manifest.json` of SHA-256 checksums. |
| `validate [--raw DIR]` | Checks a download (default: the newest one) and prints every problem it finds. |
| `build [--raw DIR]` | Validates, then rebuilds `data/catalog.db` from scratch. |
| `index` | Downloads missing card images into `data/images/` and updates the search index in `data/index/`. |
| `evaluate [--samples N] [--seed S]` | Measures identification accuracy on simulated photos (about 1 minute for 300). Results are saved in `data/benchmarks/`. |

## How the data is validated

Every run checks the data. If there's an error, it prints **all** the problems, each with a suggested fix, and exits with code 1 **without touching the existing database**.

- **Files:** every raw file must match the checksum in its manifest, so edited or corrupted downloads are rejected.
- **Each card:** required fields and types, plus known values for rarity, type, supertype, domain and orientation. No negative stats, and image URLs must use https.
- **The whole download:** the number of items must equal the API's reported total (catches missing pages), ids must be unique, and every card's set must exist.
- **Warnings** don't stop the build: a set's listed card count that doesn't match, or stale duplicates being removed (see below).

**Documented data choice:** the API lists some cards twice under the same `riftbound_id`. When one copy has a TCGplayer id and the other doesn't, the copy without one is a stale duplicate and is dropped (131 Vendetta cards as of 2026-10). Pairs that both have TCGplayer ids are real separate products, such as a normal and a "(Metal)" printing, and are both kept.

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

**Confirmation threshold:** matches scoring below **0.80** are flagged ("please confirm"). In the benchmark, every match with the wrong card name scored below 0.80, at the cost of also flagging 24% of correct matches. The full threshold table is printed by `evaluate`.

## Reproducibility

Raw downloads are never modified, and `build` reads only from them. Building twice from the same folder gives identical tables (this is tested). `build_info` in the database records which download built it.

## Roadmap

1. ~~Card catalog pipeline~~
2. ~~Download card images and build an image-embedding index (CLIP)~~
3. ~~Identify a single cropped card photo, plus an automated accuracy benchmark~~
4. Find several cards in one photo (OpenCV)
5. Personal collection database and a `scan` command
6. Streamlit web app: take a photo, confirm the matches, browse your collection
7. Benchmark on real photos

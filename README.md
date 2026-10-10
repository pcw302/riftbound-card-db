# Riftbound Card DB

Photograph your Riftbound cards and the app identifies each one and adds it to your personal collection.

**Status:** step 1 of 7 is done, the **card catalog pipeline**. It downloads every official card from the [Riftcodex API](https://api.riftcodex.com/docs), validates the data, and builds a local SQLite catalog. Image recognition and the app come next (see [Roadmap](#roadmap)).

## Quickstart

Requirements: [uv](https://docs.astral.sh/uv/getting-started/installation/) (it installs the correct Python for you).

```bash
git clone https://github.com/pcw302/riftbound-card-db.git
cd riftbound-card-db
uv sync                                   # create the virtual environment
uv run riftbound-card-db update           # download, validate and build data/catalog.db
```

No API key is needed. If the API is down or you're offline, use the copy of the data committed in `data/snapshot/`:

```bash
uv run riftbound-card-db update --source snapshot
```

Run the tests with `uv run pytest`.

## Commands

| Command | What it does |
|---|---|
| `update [--source api\|snapshot]` | `fetch` then `build`, in one step. Run it again whenever a new set is released. |
| `fetch` | Downloads cards and sets into `data/raw/<UTC timestamp>/`, with a `manifest.json` of SHA-256 checksums. |
| `validate [--raw DIR]` | Checks a download (default: the newest one) and prints every problem it finds. |
| `build [--raw DIR]` | Validates, then rebuilds `data/catalog.db` from scratch. |

## How the data is validated

Every run checks the data. If there's an error, it prints **all** the problems, each with a suggested fix, and exits with code 1 **without touching the existing database**.

- **Files:** every raw file must match the checksum in its manifest, so edited or corrupted downloads are rejected.
- **Each card:** required fields and types, plus known values for rarity, type, supertype, domain and orientation. No negative stats, and image URLs must use https.
- **The whole download:** the number of items must equal the API's reported total (catches missing pages), ids must be unique, and every card's set must exist.
- **Warnings** don't stop the build: a set's listed card count that doesn't match, or stale duplicates being removed (see below).

**Documented data choice:** the API lists some cards twice under the same `riftbound_id`. When one copy has a TCGplayer id and the other doesn't, the copy without one is a stale duplicate and is dropped (131 Vendetta cards as of 2026-10). Pairs that both have TCGplayer ids are real separate products, such as a normal and a "(Metal)" printing, and are both kept.

## Reproducibility

Raw downloads are never modified, and `build` reads only from them. Building twice from the same folder gives identical tables (this is tested). `build_info` in the database records which download built it.

## Roadmap

1. ~~Card catalog pipeline~~
2. Download card images and build an image-embedding index (CLIP)
3. Identify a single cropped card photo, plus an automated accuracy benchmark
4. Find several cards in one photo (OpenCV)
5. Personal collection database and a `scan` command
6. Streamlit web app: take a photo, confirm the matches, browse your collection
7. Benchmark on real photos

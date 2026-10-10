# Code walkthrough (after step 2)

Written 2026-10-10, after commit `dbc8cdf`. This explains how the code works and why each decision was made.

## Where things stand

- **Step 2 results:**
  - **Images:** 1,171 card images downloaded and saved as small JPEGs (74 MB in total).
  - **AI index:** the CLIP search index takes 2.5 MB. A full first run took about 80 seconds, and later runs take about 15 seconds.
  - **Early accuracy check:** 200 card images were blurred, darkened, tilted, cropped and re-compressed. The right card came first 95% of the time and was in the top 3 98% of the time. Wrong matches scored lower (0.71–0.77) than the average match (0.80), which will help decide when to ask the user to confirm a match.
- **Type hints:** every function in `src/` and `tests/` has them. `mypy`, a type checker, verifies they're correct: `uv run mypy` passes on all 18 files. The rule is written in `CLAUDE.md`.
- **Fixed during the review:** a JSON file with the wrong structure, or a missing index file, crashed with a raw Python error instead of a clear message, which broke the "fail loudly with a fix" rule. Both now give a clear error with a suggested fix, and 5 new tests cover them; 38 tests pass in total.

---

## 1. The big picture

The code is split into layers. Each folder has one job, and data only flows forward:

```
Riftcodex API ──fetch──▶ data/raw/<time>/   ──validate──▶ clean Card objects ──build──▶ data/catalog.db
 (internet)              cards.json, sets.json             (in memory)                    (SQLite)
                         manifest.json (checksums)                                            │
                                                                                              ▼
Riot image CDN ◀──────────────── images.py reads image URLs from catalog.db ──────────────────┘
       │
       ▼
data/images/*.jpg ──embed.py (CLIP)──▶ data/index/  embeddings.npy + entries.json + manifest.json
                                       (later: a photo's vector is compared to these)
```

```
src/riftbound_card_db/
  cli.py          the commands you type; connects the steps together
  errors.py       PipelineError: the one error type, always carrying a suggested fix
  files.py        shared helpers: JsonObject type, sha256_of, read_json_object
  catalog/        everything about the official card list
    fetch.py      download from the API
    models.py     what a valid card looks like (pydantic)
    checks.py     whole-download validation, finds every problem at once
    build.py      write the SQLite database
    images.py     download and shrink card images
  vision/         everything about recognising images
    embed.py      CLIP model wrapper: image → 512 numbers
    index.py      store and search those numbers
tests/            38 tests; no internet or AI model needed
```

**Why it's split this way:** later steps can be added beside these folders without changing them. Detection will go in `vision/detect.py`, the user's cards in `collection/`, and the app in `app/`.

---

## 2. The shared basics

### `errors.py`: one error type with a fix

```python
class PipelineError(Exception):
    def __init__(self, message: str, fix: str) -> None:
```

Every expected failure in the project raises this, with a message and a fix. `cli.py`'s `main()` catches it, prints `ERROR: ... Suggested fix: ...`, and returns exit code 1.

This one pattern covers the course's "inform the user, give a path to resolution" requirement everywhere. A raw Python traceback now means an *unexpected* bug, never bad data.

### `files.py`: small file helpers

- **`JsonObject = dict[str, Any]`** is a *type alias*, just a readable name for "the result of parsing a JSON object". `Any` is used because JSON values can be any type.
- **`sha256_of(path)`** gives a 64-character fingerprint of a file's bytes. Changing even one byte changes it completely, which is how hand edits and corruption are caught.
- **`read_json_object(path, required_keys, fix)`** reads a file and turns every kind of bad file into a `PipelineError`: missing, not JSON, not an object, or a missing key.

---

## 3. The catalog layer (`catalog/`)

### `fetch.py`: downloading

`fetch_all_pages()` loops `page=1, 2, 3…` until `page >= pages`. The API returns at most 100 cards per request, so 1,451 cards take 15 requests.

- **`sort=public_code`:** without a fixed order, the API could return pages in a different order between requests, and a card could be skipped or appear twice.
- **`httpx.HTTPTransport(retries=3)`:** retries *connection* failures automatically. HTTP error codes like 500 are not retried; they become a `PipelineError` that suggests `--source snapshot`.
- **The `client` parameter:** passing `None` creates a real client. Tests pass a fake one built on `httpx.MockTransport`, a function that returns made-up responses. This is called *dependency injection*, and it's why tests never need the internet.

`fetch_catalog()` saves the responses **unchanged** into a folder named after the UTC time, plus `manifest.json` holding each file's sha256.

**Key idea:** every later step reads only this folder, never the API. That makes builds reproducible: the same folder always gives the same database.

### `models.py`: what a valid card looks like

Pydantic converts a JSON dict into a typed Python object and rejects anything that doesn't fit:

```python
class Card(_Model):
    collector_number: int            # "one" → rejected
    tcgplayer_id: str | None         # may be missing (null)
    classification: Classification   # nested model, validated too
```

- **`ConfigDict(extra="ignore", frozen=True)`:** fields we don't use are ignored, and validated objects can't be changed afterwards.
- **`@field_validator`:** custom rules beyond types. Examples: stats can't be negative, `image_url` must use https, and rarity must be in `ALLOWED_RARITIES`.
- **Allowed values:** the lists of allowed values are copied from the API's `/index/*` endpoints. When a new set adds a rarity, validation fails with *"add it to ALLOWED_RARITIES in catalog/models.py"*.

  This is deliberate: accepting unknown values silently could put garbage into the database.

### `checks.py`: validating a whole download

`validate_raw(raw_dir)` runs these steps in order:

1. **`load_raw`:** check each file's checksum against the manifest. On a mismatch it stops immediately, because the content can't be trusted.
2. **`check_totals`:** the number of items must equal the API's `total`. This catches missing pages.
3. **`parse_records`:** run every item through pydantic. Each failure becomes a `Problem` that names the item, the field and a fix; it doesn't stop at the first one.
   - It uses a Python 3.12 *generic*, `def parse_records[M: BaseModel](..., model: type[M]) -> list[M]`. That means "pass a model class and get back a list of that model", so `Card` gives `list[Card]` and `Set` gives `list[Set]`.
4. **Dataset rules:** ids must be unique, and every card's set must exist. A set's card count that doesn't match is only a warning, because the API docs say that count is "if known".
5. **`drop_stale_duplicates`:** the documented rule for the 131 stale Vendetta copies.
   - If several records share a `riftbound_id` and some have a TCGplayer id, the ones without one are stale copies and are dropped.
   - Pairs where both have a TCGplayer id (normal and "Metal" printings) are real separate products and are kept.
6. If any problem is an error, raise `ValidationFailed` with the full report. Otherwise return a `Catalog`.

**Why collect problems instead of stopping at the first:** the user sees everything wrong in one run instead of fixing one issue, re-running, and finding the next.

### `build.py`: the database

- **Five tables:** `sets`, `cards`, `card_domains`, `card_tags` and `build_info`.
- **Separate domain and tag tables:** a card can have several domains, and SQL needs one row per value to filter on them ("all Fury cards"). This is called *normalisation*.
- **Rebuilt from scratch every time,** not updated in place: simpler, with no leftover rows.
- **A temporary file, then `os.replace`:** the database is written to `catalog.db.tmp` first, then swapped in. A crash mid-build leaves the old database intact.
- **Cards sorted by id before inserting,** so the same input gives an identical database. A test checks this.
- **`build_info.raw_sha256`** records exactly which download built the database. The index uses it to detect when it's out of date.

### `images.py`: card images

- **Stored once per image, not once per card:** 1,320 cards share 1,172 image URLs.
- **The file name is the hash already in the URL.** Riot's CDN names files by their content, so the name is unique and stable. The `?accountingTag=RB` query is dropped, which is how two URLs pointing at the same image were found.
- **Shrunk to 520 px JPEG:** about 40 KB instead of 780 KB. That's still more than the 224 px CLIP looks at, and enough to show in the app.
- **Download and decode check:** `image.load()` fully decodes each image, so a truncated or corrupt download fails here instead of later.
- **8 downloads at once (`ThreadPoolExecutor`):** downloading is mostly waiting on the network, so parallel downloads are about 8 times faster.
- **Resumable:** existing files are skipped, and each file is saved under a `.tmp` name and only renamed once complete. An interrupted run picks up where it stopped.

---

## 4. The vision layer (`vision/`): where the AI is

### `embed.py`: what CLIP does

CLIP is a neural network trained by OpenAI and LAION on hundreds of millions of image–caption pairs. Given any image, it outputs **512 numbers** (an *embedding*), and images that look alike get similar numbers. We never train it; we only use its output.

```python
features = self.model.encode_image(batch)
features = features / features.norm(dim=-1, keepdim=True)   # scale to length 1
```

- **Scaled to length 1:** each vector is divided by its length. After that, a dot product of two vectors equals their *cosine similarity*, from −1 (opposite) to 1 (identical). Matching then becomes a single matrix multiplication.
- **`pad_to_square`:** CLIP crops the middle square out of every image. A tall card would lose its name and text box, so we center it on a black square first. A test checks this.
- **`torch.no_grad()` and `model.eval()`:** we're only predicting, not training, so PyTorch can skip the bookkeeping that training needs. This makes it faster and uses less memory.
- **`ImageEmbedder` (a `Protocol`):** this means "anything with an `embed(images) -> array` method". The real `Embedder` fits, and so does the tests' `FakeEmbedder`, so tests run in milliseconds without the 580 MB model.
- **The model:** `ViT-B-32` with `laion2b_s34b_b79k` weights. PyTorch is installed from its CPU-only index (set in `pyproject.toml`), which avoids a multi-GB GPU download.

### `index.py`: storing and searching

- **`embeddings.npy`** is a 1,171×512 grid of numbers, one row per image.
- **`entries.json`** says which image each row is, and **which card ids** use that image (a list, because of Metal and other reprints).
- **`manifest.json`** records the model name, the catalog fingerprint and a checksum.

**Searching** (`Index.nearest`):

```python
scores = vectors @ self.embeddings.T   # every photo vs every card at once
top = np.argsort(-scores, axis=1)[:, :k]
```

**Safety checks:**

- `load_index` refuses an index built for a different catalog, a different model, or with damaged files, and tells you to run `update`. This stops photos being matched against an outdated card list.
- `build_index` reuses existing vectors when it can, so after a new set only the new cards are run through CLIP. It also only loads the model when something needs embedding (`make_embedder` is called lazily), which is why repeat runs take 4 seconds instead of 15.

---

## 5. `cli.py`: connecting the steps

`update` = `fetch` → `build` (which validates first) → `index`.

- **`--source snapshot`** skips `fetch` and uses `data/snapshot/`.
- **`--catalog-only`** skips images and the index.

`COMMANDS` maps each command name to its function, and `main()` is the only place errors are turned into messages.

## 6. Tests (38, about 6 seconds)

- **`conftest.py`:** `make_card(n, **{"classification.rarity": "Mythic"})` builds a valid card with one deliberate fault. `write_raw()` writes a download folder with a correct manifest.
- **Every failure in the validation table has a test**, asserting both that it fails and that the message says *what* went wrong.
- **No real network or model:** fetch tests use `httpx.MockTransport`, and index tests use a `FakeEmbedder` that turns an image's average colour into a vector.

Commands:

```bash
uv run pytest                                              # all tests
uv run pytest tests/test_validate.py::test_missing_field   # one test
uv run mypy                                                # check type hints
```

---

## 7. Still open (not fixed; none blocks step 3)

1. **`data/raw/` grows by about 2 MB every `update`.** Nothing deletes old downloads. They're useful for reproducing old builds, but a "keep the last N" cleanup would help.
2. **The data folder is relative to where you run the command.** Running from another folder creates a new `data/` there. A fix would be to locate it from the project root.
3. **Every command loads PyTorch at startup,** adding about 2 seconds even to `validate`. Loading it only when needed would fix that.
4. **There's no fully offline scanning yet.** The snapshot covers the catalog only. The plan was to commit an index built from the snapshot, which needs a decision on where it lives so `update` doesn't keep changing a committed file.
5. **Not covered by tests:** the real CLIP model, and the full `update` command with images, because both need the internet. A manual run covers them.
6. **The stale-duplicate rule depends on how the API currently lists cards.** If the API changes how it lists them, the rule simply drops nothing, so the safe outcome is keeping both copies.

## Next: step 3

Identify a photo of a single cropped card, and build a repeatable, seeded accuracy benchmark that turns the early 95% / 98% check into a measured result.

# Card prices plan (TCGplayer market price)

**Goal:** tapping a card shows its current TCGplayer price, and the top of a collection
page shows what the whole collection is worth. Each copy is recorded as Normal or Foil,
so the total uses the right price.

Status: **built** (all 7 steps), 2026-10-21. Researched the same day.

## Where the prices come from

- **TCGplayer's own API is closed to new developers** (no new keys since late 2024), so the
  app can't call it directly.
- **[tcgcsv.com](https://tcgcsv.com/)** republishes TCGplayer's catalog and prices as free
  JSON, updated once a day (about 20:00 UTC; `last-updated.txt` gives the time). Riftbound
  is **category 89**, and each set is a "group":
  - `https://tcgcsv.com/tcgplayer/89/groups`: 14 groups (OGN 24344, SFD 24519, UNL 24560, VEN 24698, …)
  - `https://tcgcsv.com/tcgplayer/89/{groupId}/prices`: per product, `lowPrice`, `midPrice`,
    `highPrice`, `marketPrice` and `subTypeName` (`Normal` or `Foil`), in US dollars.
  - It returns an empty reply to clients without a real `User-Agent`, so send
    `riftbound-card-db (class project)`.
- **Matching is already possible:** our catalog stores each card's `tcgplayer_id`, which is
  tcgcsv's `productId`. Measured against today's data, **1,197 of 1,320 cards get a price
  (91%)**: every OGN, OGS, SFD, UNL, PR and JDG card, 106/133 OPP and 131/227 VEN. The rest
  have no `tcgplayer_id` in Riftcodex, so they show "no price", never a guess.
  **Update 2026-12-01:** checked card by card, the gaps had two causes. (1) 96 VEN cards have
  no `tcgplayer_id` in Riftcodex (TCGplayer listed them after Riftcodex's last download, and
  Riftcodex blocks scripts since 2026-11-28). `prices` now also downloads each group's
  `/products` list and gives such a card the one product of its set with its printed number
  (`prices.match_products`, stored in prices.db's `card_products`). All 96 matched, and every
  product name agrees with ours. The one exception, the Legend "Defender of Tomorrow", is
  "Jayce, Defender of Tomorrow (Overnumbered)" on TCGplayer. Several matches, a product
  another card already has, or no match leave the card without an id, and `prices` lists
  it. (2) 27 OPP Metal promos have ids but no sales, so TCGplayer has no market price. That
  is the true answer, and they stay "no price".
- The price used is **`marketPrice`**: TCGplayer's estimate from recent sales, which is
  what collectors quote. Low and high are shown on the card page for context.
- **Credit:** the page says "Prices: TCGplayer market price, via tcgcsv.com, updated <date>",
  and each card links to its TCGplayer page (`https://www.tcgplayer.com/product/<id>`).

## Decision (2026-10-21): track Normal / Foil per copy

The same card is priced separately as **Normal** and **Foil**, and the two can be far apart.
Today 454 priced cards have both, 705 are Foil only (cards only printed foil) and 38 are
Normal only. **The user chose to record the finish of every copy**, so totals are exact.

### Database (`collection/db.py`, a new `MIGRATIONS` step, version 4)

- `collection_entries` gets a `finish` column (`'normal'` or `'foil'`, `CHECK`ed), and its
  primary key becomes `(user_id, card_id, finish)`, so 2 normal and 1 foil copy are two rows.
  SQLite can't change a primary key in place. The migration therefore creates
  `collection_entries_v4`, copies every row in with `finish = 'normal'`, drops the old
  table and renames the new one, all inside the migration's transaction.
- `scan_cards` gets `chosen_finish` (NULL when the card was skipped).
- **Existing copies become `'normal'`** because nothing better is known. For a card that
  only exists in foil, the price lookup falls back to the Foil price and the card page
  says "(only printed in foil)", so old copies of foil-only cards aren't valued at $0.
  The user can fix any copy's finish on the card page.
- API, still the only way in (permission checks unchanged):
  - `add_cards(..., finish="normal")`, `remove_card(..., finish="normal")`
  - `collection(con, viewer, owner) -> {card_id: quantity}` stays (total over both
    finishes), so the CLI, filters and tiles keep working unchanged.
  - New `collection_finishes(con, viewer, owner) -> {card_id: {"normal": n, "foil": m}}`
    for prices and the card page.
  - `ScanCardRecord` gets `chosen_finish`.

### Choosing the finish

- **When scanning,** each card's default finish is the one it exists in: **Foil** if the
  card is only sold in foil (known from `prices.db`), otherwise **Normal**. The camera
  can't reliably see foil, so the review page gets a **Normal / Foil** toggle per card,
  shown only for cards that exist in both.
- **CLI `scan`** uses the same default. `--foil` marks every card in the photo as foil,
  for a photo of foils.
- **Card page:** one copies stepper per finish ("Normal ×2  − +", "Foil ×1  − +"), and
  only the finishes the card exists in.
- `collection` (CLI) lists foil copies separately, e.g. `2× Jinx … (+1 foil)`.

## Design (same rules as the catalog: raw downloads kept, rebuilt from them)

1. **`catalog/prices.py`: `fetch_prices(client)`**
   - Downloads the groups list and each group's prices into
     `data/raw_prices/<UTC timestamp>/` (`groups.json`, `prices/<groupId>.json`,
     `manifest.json` with each file's sha256 and tcgcsv's `last-updated` time). Never edited afterwards.
   - About 15 small requests, a few seconds. Uses an `httpx.Client` passed in, so tests
     use `httpx.MockTransport`.
2. **`build_prices(raw_dir, prices_db)`**: validates the files (an empty download or a
   missing `marketPrice` field is a `PipelineError` with a fix), then writes
   **`data/prices.db`** with a `.tmp` file + `os.replace`, like `build_db`:
   - `prices(tcgplayer_id, finish, market, low, mid, high)` with primary key `(tcgplayer_id, finish)`
   - `price_info(raw_dir, raw_sha256, tcgcsv_updated, built_at)`
   - Kept separate from `catalog.db`: prices change daily, but the catalog only changes when a set comes out.
   - Refuses a price list more than 10% smaller than the current one unless given `--allow-shrink`,
     like the catalog does.
3. **CLI:** `uv run riftbound-card-db prices` refreshes prices on its own, and
   `update` runs it at the end (`update --no-prices` skips it). A snapshot source for
   offline tests, like `--source snapshot`.
4. **`catalog/lookup.py`: `card_prices(prices_db, catalog_db, card_ids) -> dict[str, CardPrice]`**
   - `CardPrice(normal, foil, low, high, tcgplayer_id)`, plus `.finishes` (which exist)
     and `.for_finish(finish)`: that finish's market price, falling back to the other
     finish only when the card isn't sold in that finish (the migrated copies above).
   - A missing `prices.db` gives no prices, not an error: the app still works before the first download.
5. **Collection value:** `collection_view.py` gets `value(finishes, prices)`, which returns
   (total dollars, priced copies, unpriced copies) and adds up quantity × price per finish.
   Only cards in the collection are looked up: one query.

## Web pages

- **Collection pages** (`/collection` and `/u/{owner}`), under the title:
  a stat row in the mockup's `.stats` style showing **Est. value $1,234.56** · cards · unique,
  with a small line "123 cards have no price · TCGplayer market prices via tcgcsv.com,
  updated 21 Oct". When filters are on, it also shows the value of the cards shown.
  Another user's collection shows its value too, because they shared it.
- **Sort by price:** add `price` to `SORTS` (most valuable first; unpriced cards last).
- **Tiles:** the price under the code (e.g. `OGN · 041 · $3.25`), so the grid shows value at a glance.
- **Card page** (`/u/{owner}/cards/{id}`): a "Price" block with Market (Normal) and Market (Foil),
  Low–High, a stepper per finish with "copies × price = $X", the update date, and a **View on TCGplayer** link.
- **Tiles** show a small "Foil" mark when any copy is foil.
- **Stale prices:** if the prices are older than 7 days, the collection page says so,
  with the fix `uv run riftbound-card-db prices`.
- Prices are read from `prices.db` only, never fetched while a page loads, so pages stay
  fast and work offline, and tcgcsv is asked once a day at most.

## Tests (no network)

- `fetch_prices` with `httpx.MockTransport`: saves raw files and the manifest, sends a User-Agent,
  and fails loudly on an empty or malformed reply.
- `build_prices`: Normal/Foil rows, shrink refusal, atomic replace.
- Migration v4: a version-3 database with copies upgrades to `finish='normal'` rows, keeps
  every quantity, and a normal and a foil copy of one card become two rows.
- `card_prices` and `for_finish`: the right finish, the fallback for foil-only cards, no id → unpriced.
- Default finish when scanning (foil-only → Foil), the review toggle, CLI `scan --foil`.
- Web: the collection page shows the total and the unpriced count, the card page shows both
  finishes and the TCGplayer link, sort by price, stale warning, and no `prices.db` → no prices but 200.

## Steps

1. `fetch_prices` + `build_prices` + the `prices` command + tests.
2. `card_prices` + `for_finish` + tests.
3. Migration v4 (`finish`), the `db.py` API changes, and the CLI (`scan --foil`, `collection`) + tests.
4. Scanning: default finish, review page toggle, `chosen_finish` in the scan record.
5. Card page: price block and a stepper per finish.
6. Collection value row, tile price and Foil mark, sort by price, stale warning.
7. Docs: README command table, CLAUDE.md, `docs/database-schema.md` (v4 and prices.db).

## Sources

- [tcgcsv.com](https://tcgcsv.com/) (checked live: category 89, 14 groups, `Normal`/`Foil` prices)
- [TCGplayer API alternatives for developers (2026)](https://cardgrader.ai/blog/tcgplayer-api-alternatives)
- [TCG API: TCGplayer API closed](https://tcgapi.dev/compare/tcgplayer-api/) (a paid vendor; only used to confirm the closure)

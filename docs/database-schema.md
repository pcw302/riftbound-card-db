# Database schema map

The project uses three SQLite databases, kept as separate files on purpose:

| File | Holds | Rebuilt? | Defined in |
|---|---|---|---|
| `data/catalog.db` | Every official card and set, from the Riftcodex API | **Yes:** rebuilt from scratch on every `update` | `src/riftbound_card_db/catalog/build.py` |
| `data/collection.db` | Users, their collections, sharing and scan history | **Never:** this is user data | `src/riftbound_card_db/collection/db.py` |
| `data/prices.db` | TCGplayer market prices (from tcgcsv.com), per product and finish | **Yes:** rebuilt by `prices` (and `update`), from `data/raw_prices/` | `src/riftbound_card_db/catalog/prices.py` |

Keeping them apart means refreshing the card list or the prices can never erase anyone's collection, and prices (which change daily) can be refreshed without rebuilding the catalog.

The admin page (`/admin` → Database schema) draws every table, column and link, read from the files themselves (`admin/schema.py`), so it is always current.

The diagrams below are [Mermaid](https://mermaid.js.org/) and render as pictures on GitHub. In VS Code, install the "Markdown Preview Mermaid Support" extension to see them.

## How the two databases connect

```mermaid
flowchart LR
    subgraph catalog["catalog.db (rebuilt by update)"]
        cards[cards]
    end
    subgraph collection["collection.db (user data, kept)"]
        entries[collection_entries]
        scan_cards[scan_cards]
    end
    subgraph pricesdb["prices.db (rebuilt by prices)"]
        prices[prices]
        card_products[card_products]
    end
    entries -- "card_id = cards.id" --> cards
    cards -- "tcgplayer_id" --> prices
    card_products -- "card_id = cards.id" --> cards
    scan_cards -- "predicted_id / chosen_id = cards.id" --> cards
```

A collection stores only a card's **id**. Name, set, rarity and image are looked up in `catalog.db` when needed (`catalog/lookup.py`).

SQLite can't enforce a link between two files, so the code makes sure only ids from the catalog are ever saved. The `collection` command lists any id that later disappears from the catalog instead of hiding it.

---

## `catalog.db`: the official card list

```mermaid
erDiagram
    sets ||--o{ cards : "contains"
    cards ||--|{ card_domains : "has 1-2"
    cards ||--o{ card_tags : "has"

    sets {
        TEXT set_id PK "e.g. OGN"
        TEXT name "e.g. Origins"
        INTEGER card_count
        TEXT published_on
    }
    cards {
        TEXT id PK "Riftcodex id, the only unique key"
        TEXT riftbound_id "printed code, NOT unique"
        TEXT tcgplayer_id "nullable"
        TEXT name
        TEXT set_id FK
        INTEGER collector_number
        TEXT type "Unit, Spell, Gear, Legend, Battlefield, Rune"
        TEXT supertype "nullable: Champion, Signature, Basic, Token"
        TEXT rarity "Common ... Showcase, Promo"
        INTEGER energy "nullable"
        INTEGER might "nullable"
        INTEGER power "nullable"
        TEXT text_plain
        TEXT flavour "nullable"
        TEXT artist
        TEXT image_url
        TEXT orientation "portrait or landscape"
        INTEGER alternate_art "0/1"
        INTEGER overnumbered "0/1"
        INTEGER signature "0/1"
    }
    card_domains {
        TEXT card_id PK,FK
        TEXT domain PK "Fury, Calm, Mind, Body, Chaos, Order, Colorless"
    }
    card_tags {
        TEXT card_id PK,FK
        TEXT tag PK "e.g. Jinx, Noxus"
    }
    build_info {
        TEXT raw_dir "download folder used"
        TEXT raw_sha256 "fingerprint of that download"
        INTEGER card_count
        TEXT built_at
    }
```

- **`sets`:** one row per set (8 as of 2026-10).
- **`cards`:** one row per printing (1,555 on 2026-12-15). The normal, "(Metal)", "(Signature)" and alternate-art versions of a card are separate rows.
- **`card_domains`, `card_tags`:** a card can have several domains and tags, so each value gets its own row. That makes "all Fury cards" a simple query.
- **`build_info`:** a single row recording which download built this database. The search index stores the same `raw_sha256`, so it can tell when it's out of date.

## `collection.db`: users and their collections

```mermaid
erDiagram
    users ||--o{ collection_entries : "owns"
    users ||--o{ collection_shares : "shares (as owner)"
    users ||--o{ collection_shares : "is shared with (as viewer)"
    users ||--o{ scans : "owns / made"
    scans ||--|{ scan_cards : "found"
    users ||--o{ imports : "owns / added"
    imports ||--|{ import_cards : "added"
    users ||--o{ trade_requests : "proposes / receives"
    trade_requests ||--|{ trade_request_items : "lists"
    users ||--o{ saved_decks : "owns"
    saved_decks ||--o{ saved_deck_cards : "holds"
    saved_decks ||--o{ saved_deck_problems : "import lines to fix"

    users {
        INTEGER id PK
        TEXT name UK "first user is 'me'"
        TEXT created_at
        TEXT google_sub UK "Google's permanent account id; NULL = never signed in"
        TEXT email UK "verified email; lets a Google account claim this user"
        INTEGER is_admin "0 or 1; can open the admin dashboard (version 6)"
    }
    collection_entries {
        INTEGER user_id PK,FK
        TEXT card_id PK "cards.id in catalog.db"
        TEXT finish PK "normal or foil (version 4)"
        INTEGER quantity "always > 0"
        TEXT added_at
        TEXT updated_at
    }
    collection_shares {
        INTEGER owner_id PK,FK "whose collection"
        INTEGER viewer_id PK,FK "who gets access"
        TEXT permission "view or edit"
        TEXT granted_at
    }
    scans {
        INTEGER id PK
        INTEGER user_id FK "whose collection it was added to"
        TEXT photo_file "copy in data/scans/, named by sha256"
        TEXT scanned_at
        INTEGER scanned_by FK "who made the scan (added in version 2; NULL for older scans)"
    }
    scan_cards {
        INTEGER scan_id PK,FK
        INTEGER position PK "1 = first card found"
        TEXT corners "JSON: where the card was in the photo"
        TEXT predicted_id "the app's best guess"
        REAL predicted_score "0-1 similarity"
        TEXT chosen_id "what the user confirmed, NULL = skipped"
        TEXT chosen_finish "normal or foil (version 4); NULL = skipped or older scan"
    }
    imports {
        INTEGER id PK
        INTEGER user_id FK "whose collection (version 5)"
        INTEGER added_by FK "who added the list"
        TEXT source "text, csv or set"
        INTEGER line_count
        TEXT created_at
        TEXT undone_at "NULL until undone"
    }
    import_cards {
        INTEGER import_id PK,FK
        TEXT card_id PK "cards.id in catalog.db"
        TEXT finish PK "normal or foil"
        INTEGER quantity "copies this import added"
    }
    trade_requests {
        INTEGER id PK
        INTEGER requester_id FK "who proposed it"
        INTEGER recipient_id FK "who answers it"
        TEXT status "pending, accepted or declined"
        TEXT created_at
        TEXT resolved_at "NULL while pending"
    }
    trade_request_items {
        INTEGER trade_id PK,FK
        TEXT side PK "offer (requester gives) or demand (requester receives)"
        TEXT card_id PK "cards.id in catalog.db"
        TEXT finish PK "normal or foil"
        INTEGER quantity "1 to 999"
    }
    saved_decks {
        INTEGER id PK
        INTEGER user_id FK "whose deck (version 8)"
        TEXT name "1 to 60 characters"
        TEXT description "up to 2,000 characters"
        INTEGER public "0 = only the owner, 1 = every signed-in user can see and copy it"
        TEXT created_at
        TEXT updated_at
    }
    saved_deck_cards {
        INTEGER deck_id PK,FK
        TEXT section PK "legend, extra_legend, champion, main, battlefield, rune or sideboard"
        TEXT card_id PK "cards.id in catalog.db"
        INTEGER quantity "1 to 99"
    }
    saved_deck_problems {
        INTEGER deck_id PK,FK
        INTEGER position PK "order shown"
        TEXT section "where the card was going, or NULL"
        TEXT line "as pasted, or read from a code"
        TEXT message "why it couldn't be read"
    }
```

- **`users`:** everyone who can own a collection. The web app signs people in with Google, so there are no passwords here: `google_sub` links a user to a Google account, and `email` lets an existing user (like `me`) be claimed by the Google account with that verified email (`user email NAME EMAIL`). See [google-login.md](google-login.md).
- **`collection_entries`:** one row per (user, card, finish) with a quantity, so 2 normal and 1 foil copy of a card are two rows (TCGplayer prices the finishes differently). Scanning the same card again adds 1, and removing the last copy deletes the row. `db.collection()` adds the finishes together; `db.collection_finishes()` keeps them apart.
- **`collection_shares`:** sharing permissions, and the part that makes multiple users possible.
  - A row means *viewer* may see (`view`) or also change (`edit`) *owner's* collection.
  - Sharing is one-way: A sharing with B doesn't let A see B's collection.
  - Everyone always has full access to their own collection, so that needs no row.
  - Every read and write of a collection goes through `can_view` / `can_edit` in `collection/db.py`.
- **`imports` + `import_cards`:** bulk add ([bulk-add-plan.md](bulk-add-plan.md)). Each pasted list, CSV or filled-in set is one import, saved in one transaction with the copies it adds. `db.undo_import` removes exactly those copies within a day (`UNDO_WINDOW`), never more than are still there, and sets `undone_at` so it can't run twice.
- **`trade_requests` + `trade_request_items`:** trades between players (`collection/trading.py`, version 7). The requester needs a `view` share from the recipient. Nothing moves until the recipient accepts; then both sides move in one transaction, after checking again that each player still has the copies. The recipient can decline (kept in the history); the requester can cancel a pending trade, which deletes it (nothing moved, so nothing is worth keeping). `delete_user` deletes a user's trades on both sides.
- **`saved_decks` + `saved_deck_cards`:** the deck builder ([deck-builder-plan.md](deck-builder-plan.md), version 8). Each deck stores the printing picked for each card, per section; the rules and the owned/missing counts go by card name, so any printing counts. A deck may be saved while it breaks the rules (half-built); `collection/decks.py` only refuses unknown cards and cards in a section that can't take them (a rune in the main deck). Private decks are seen by their owner only; public ones by every signed-in user, who can copy them. `delete_user` deletes a user's decks. `extra_legend` (version 9) holds a Neeko deck's 3 extra Legends. **`saved_deck_problems`** (version 9): the lines of an import that couldn't be read (a misspelt name, a card a deck code has that our catalog doesn't, a cut-off code); the rest of the deck is imported, and these stay with the deck, shown to its owner in the builder, until fixed or dropped. "Saved" keeps the names apart from the planned tournament decks, which will live in their own `decks.db` ([top-decks-plan.md](top-decks-plan.md)).
- **`scans` + `scan_cards`:** the history of every scan. Comparing `predicted_id` with `chosen_id` across real scans gives real accuracy numbers.

### Rules the database itself enforces

- `PRAGMA foreign_keys = ON` (set in `connect()`): a collection row, share or scan can't point to a user that doesn't exist.
- `quantity > 0`, `finish IN ('normal', 'foil')`, `permission IN ('view', 'edit')` and `owner_id != viewer_id` are `CHECK` constraints.
- A scan is saved in **one transaction**: the scan record, its cards and the collection update all happen, or none do.

### Schema versions

`PRAGMA user_version` stores the schema version (currently **9**: version 2 added `scans.scanned_by`, so a scan records who made it as well as whose collection it went into; version 3 added `users.google_sub` and `users.email` for signing in with Google; version 4 added `collection_entries.finish` and `scan_cards.chosen_finish`. Because the primary key changed, version 4 rebuilds `collection_entries`: new table, copy every row in as `'normal'`, drop the old one, rename; version 5 added `imports` and `import_cards` for bulk add; version 6 added `users.is_admin`, set with `user admin NAME [--remove]`; version 7 added `trade_requests` and `trade_request_items` for trading; version 8 added `saved_decks` and `saved_deck_cards` for the deck builder; version 9 rebuilds `saved_deck_cards` to allow the `extra_legend` section (Neeko) and adds `saved_deck_problems`). When the schema needs to change:

1. Append the SQL for the change to `MIGRATIONS` in `collection/db.py`. Never edit `SCHEMA_V1`, because existing databases are already at version 1.
2. `connect()` notices the older version and applies the new step, inside a transaction.
3. A database from a *newer* program is refused with a clear message instead of being damaged.

### Likely future additions

These would be new migrations, and none needs the existing tables to change:

- **other sign-in services:** a `user_logins` table (provider, subject, user) if GitHub or Discord sign-in is added next to Google;
- **wishlists:** a table keyed by `user_id` and `card_id`, like `collection_entries`;

## `prices.db`: TCGplayer prices

Built by `catalog/prices.py` from a raw download in `data/raw_prices/<UTC time>/` (kept unchanged, with sha256 checksums, like the catalog's raw files). See [price-plan.md](price-plan.md).

- **`prices`:** one row per (`tcgplayer_id`, `finish`), with `market`, `low`, `mid` and `high` in US dollars. `market` is TCGplayer's estimate from recent sales; it can be NULL.
- **`card_products`** (2026-12-01): a TCGplayer id for each catalog card that has none (`card_id`, `tcgplayer_id`), found by `match_products` from tcgcsv's product lists: the one product of the card's set with its printed number (`084a/166`). Rebuilt with the prices, from the same raw download plus `catalog.db`.
- **`price_info`:** which raw download built it and when tcgcsv's prices were current (`tcgcsv_updated`).
- A card is priced by joining its TCGplayer id to `prices.tcgplayer_id`: `cards.tcgplayer_id` (catalog.db), else `card_products.tcgplayer_id`; `card_prices()` attaches the two files. On 2026-12-01, 1,528 of 1,555 cards have a market price. The other 27 are the Metal tournament promos (OPP): TCGplayer lists them but has no recent sales, so they show "no price". Each of their names has a priced ordinary printing, so deck costs aren't affected.
- A copy recorded in a finish the card isn't sold in (e.g. a pre-version-4 'normal' copy of a foil-only card) is valued at the other finish's price.

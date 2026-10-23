# Bulk add plan

**Goal:** let people add an existing collection (often hundreds or thousands of cards)
without photographing every card. Status: **all 5 steps done** (`collection/bulk.py`: reading and matching; schema v5 with `db.save_import` / `undo_import`; `/add` + preview and the `import` command). Decided while building: a close name is never pre-chosen (the row starts on Skip); a name with several printings starts on the likeliest (`CardMatcher.best_guess_first`); bulk add goes into your own collection only, like scanning; filling in a set skips the preview (every box is already one exact card) and a mistyped box brings the page back with every count kept. Built after the refactor in
[refactor-plan.md](refactor-plan.md), which prepares the code for it.

## Three ways in, one review step

1. **Paste a list** (`/add`, a textarea). One card per line, in the forms people
   already write lists in:
   - `3 Jinx - Loose Cannon`, `3x Jinx - Loose Cannon`, `Jinx - Loose Cannon x3`
   - by printed code: `OGN-202`, `OGN 202/298`, `ogn·202/298`, `2 UNL-125`
   - a finish word anywhere: `foil`, `(foil)`, `*F*` → Foil; otherwise Normal
   - blank lines and lines starting with `#` or `//` are ignored (deck-list style headers).
2. **Upload a CSV** (same page). Recognised columns by header name, case-insensitive:
   `Quantity`/`Qty`/`Count`, `Name`, `Set`/`Set Code`, `Number`/`Card Number`,
   `Printing`/`Finish`/`Foil`, and `Product ID`/`TCGplayer Id`. The **TCGplayer app's
   collection export** has `Product ID`, which is our `cards.tcgplayer_id`, so those rows
   match exactly. Unknown columns are ignored and named in the preview.
3. **Fill in a set** (`/add/set/{set_id}`): every card of one set as a compact list
   (picture, name, number) with Normal and Foil count boxes. It's the fastest way to
   enter a binder or box sorted by set. Only boxes that were changed are sent.

All three produce the same thing, a list of **lines**: (quantity, finish, what was typed),
which goes through one **matching** step and one **preview** page.

## Matching (no OCR, no AI)

Using the shared matcher `catalog/match.py::CardMatcher` (refactor step 6), so scanning
and bulk add agree. Every lookup returns a list of card ids:

1. TCGplayer product id (`cards_for_tcgplayer_id`) → usually one card, but not always
   (678054 is two): several become choices.
2. Printed code (`CODE_PATTERN`, the same rule as reading a card's corner) → exact.
   Several printings share a code (normal + promo): they become choices.
3. Exact name (case and punctuation ignored) → confident if one printing; several
   printings (normal / Metal / Signature / alternate art) → choices, best guess first:
   the plain printing, then the newest set.
4. Close name (`difflib` ≥ 0.85, like the OCR name match) → shown as **"Did you mean …?"**
   (amber), never added silently.
5. Nothing → **not found**, with a search box (like the review page's).

## Preview (like the scan review page)

- One row per line: what was typed → the matched card (picture, name, set, number),
  quantity and finish (editable), a status badge: green **Exact**, amber **Check**
  (close name or several printings), red **Not found**.
- Summary at the top: "312 lines · 298 matched · 9 to check · 5 not found · est. $1,234
  (prices)". Buttons: **Add matched cards** and per-row **Skip**.
- Kept between requests with the **same pending-review storage as scans**
  (`data/pending/<kind>/<token>/`, owner-checked, deleted after a day). The refactor
  generalises it.
- Large lists: the preview shows problem rows first and collapses exact matches into
  a count with "Show all".

## Saving and undo

- One transaction for the whole list, through `db.add_copies` (from the refactor),
  with the same permission and card-id checks as everything else. A partly bad list
  never half-saves: rows still marked Not found are skipped, not errors.
- **Import history (schema v5):** `imports` (id, user_id, added_by, source
  `text`/`csv`/`set`, created_at, line_count) and `import_cards` (import_id, card_id,
  finish, quantity). Settings → **Recent imports** lists them, and an import can be
  **undone** within its first day: it removes exactly the copies it added, as far as
  they're still there (a card removed since is not removed twice).
- Bulk add into someone else's collection follows sharing: only with **edit** access.

## Command line

`uv run riftbound-card-db import FILE [--user U] [--owner O] [--auto]`, for `.txt` or
`.csv`. Without `--auto`, it prints the preview and asks before saving; with `--auto`, it
adds exact matches only and lists the rest. `--dry-run` only prints the preview.

## Limits and safety

- At most 5,000 lines and 1 MB per list; at most 999 copies of one card per line.
  Bigger is refused with a fix ("split the file").
- CSV is read with Python's `csv` module (quoting, commas in names), UTF-8 with BOM
  allowed (Excel). Nothing in a file is ever executed or rendered as HTML (Jinja escaping).

## Tests

- Parsing each line format, finish words, comments, quantities, limits.
- Matching: product id, code, exact name, printings as choices, close name is "Check",
  nothing is "Not found".
- CSV: TCGplayer-export headers, BOM, extra columns, missing quantity → 1.
- Web: paste → preview → add; skip rows; edit a quantity; another user's preview is 404;
  view-only owner is 403; undo an import.
- CLI: `import --dry-run`, `--auto`.

## Steps

1. `collection/bulk.py`: line parsing and CSV reading → `Line`s; matching → `Match`es.
2. Schema v5 (`imports`, `import_cards`) + `db.save_import` / `undo_import`.
3. `/add` (paste + CSV) and the preview page; the CLI `import` command.
4. `/add/set/{set_id}` (fill in a set).
5. Recent imports + undo on Settings. Docs.

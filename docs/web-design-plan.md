# Web app design plan (step 6)

The design has been chosen and the user likes the mockup. It lives in `design/`. To see it:

```bash
uv run riftbound-card-db update                 # if data/images/ doesn't exist yet
uv run python design/copy_images.py             # card pictures for the mockup (design/img/ is gitignored)
uv run python -m http.server 8765 --bind 127.0.0.1 --directory design   # http://localhost:8765
```

| File | What's in it |
|---|---|
| `design/tokens.css` | Every colour, font, size, spacing and radius value. **Carry this file into the real app unchanged.** |
| `design/app.css` | The layout and components: nav, card grid and tile, chips, review panel, rows and dialog. |
| `design/index.html` | All the screens on one page: Scan, Review, Collection, Shared, Settings and a Style guide. |
| `design/mockup.js` | Fake data and page switching. In the real app the server renders these pages, so this file is thrown away. |

The Review screen's "Your photo" crops come from the AI detector run on `data/real_photos/IMG_9360.jpeg`. The "How" lines are what `identify` printed for that photo. Card 4 is shown as unsure on purpose, to demonstrate the amber style.

## Stack

FastAPI, Jinja2 templates and plain CSS, with no Streamlit and no JavaScript framework. Pages are plain forms and links, with GET query strings for the collection filters so they can be bookmarked. Vanilla JS is limited to the photo preview and optional live filtering.

The plan is to add a vendored copy of **Pico CSS** (MIT) underneath our CSS for form defaults. The mockup doesn't use it yet. If it fights the mockup's look, drop it: the mockup already styles everything it shows.

## Design rules

- **Dark slate layers:** `--bg` `#0f1117`, then `--surface-1`, then `--surface-2`. Show elevation with borders, not shadows.
- **One UI accent: violet `--accent` `#8b7cf6`.** It's used for buttons, links and the active tab, and nowhere else.
- **Splashes of colour are domain colours.** Fury red, Calm green, Mind blue, Body orange, Chaos purple, Order gold and Colorless grey. They appear only as the 3 px strip on top of a card tile, the filter chips and the detail chip, and **always with the domain name next to them** (never colour alone).
- **Status colours mean something:** green for confident or added, amber for "check this one", red for remove or errors.
- **Rarity** is a small diamond plus its name. Whole tiles are never coloured by rarity.
- **Fonts:** Inter for the interface and body text, and Cinzel for page titles only. Both use the OFL licence. The real app should self-host the `.woff2` files rather than load them from Google Fonts.
- **Phone first:**
  - a bottom tab bar under 768 px, and a top bar above that;
  - a card grid of `repeat(auto-fill, minmax(var(--tile-min), 1fr))`, which gives 3 columns on a 360 px phone;
  - touch targets at least 44 px tall;
  - inputs at 16 px so iOS doesn't zoom in.
- **Card images** use `aspect-ratio: 5/7` with `object-fit: contain`, so landscape battlefields fit the same tile.

## Pages, and the code they map to

| Page | Route | Backed by |
|---|---|---|
| Scan (upload, using `capture="environment"`) | `GET/POST /scan` | `load_photo` → `scan_photo` (load the models **once** at app start-up: about 4 s) |
| Review (one panel per card, radio buttons for the printings, skip, search) | `GET/POST /scans/{id}` | `ScannedCard.candidates`, `.confident`, `.several_printings`, `.how`; `store_photo` + `db.save_scan` |
| My collection (search, domain chips, sort, type) | `GET /collection` | `db.collection` + `card_details` |
| Someone else's collection (read-only unless shared with edit) | `GET /u/{owner}` | the same template; `can_view`/`can_edit` decide what's shown |
| Shared with me | `GET /shared` | `collection_shares` via `db.py` |
| Sharing settings | `POST /share` | `db.share` / `db.unshare` |

Every collection read or write goes through `collection/db.py`, as `CLAUDE.md` requires.

## Ordered steps

1. ~~Create `web/app.py` with `base.html` (the nav) and `tokens.css` + `app.css` copied from `design/`.~~ Done, with **sign-in with Google** (`web/auth.py`, `docs/google-login.md`): every page asks for `current_user`, and pages not built yet show a placeholder.
2. ~~Build the card tile and grid as a Jinja macro, then the collection page with GET filters.~~ Done: `templates/cards.html` (tile and grid), `web/collection_view.py` (filters and sorting), and card pictures served from `data/images/` at `/images/`. The domain chips are checkboxes in the GET form, and a two-domain card splits the tile strip between both colours. Tiles aren't clickable yet: the card detail with the copies stepper comes with the editing controls in step 4.
3. ~~Build the scan upload page, then the review page.~~ Done (`web/scanning.py`, `scan.html`, `review.html`). A scan waiting for review is kept in `data/pending_scans/<token>/` until it's saved; abandoned ones are deleted after a day. The page works without JavaScript: the Search buttons and Add button post the same form.
4. ~~Build the shared list, the owner view and the sharing form.~~ Done: `/shared`, `/u/{owner}` (the collection template with a View only / Edit banner), the card page `/u/{owner}/cards/{id}` with the copies stepper (only with edit access), and sharing on Settings (`POST /share`). The mockup's card dialog became a page, so it works without JavaScript. In test mode, Settings can switch user to try sharing on one computer.
5. ~~Add the empty states, error messages with a suggested fix (`PipelineError`), and focus styles.~~ Done: every failure is an HTML page with a suggested fix and, when signed in, the navigation (unknown page 404, wrong method 405, bad form 400, `PermissionDenied` 403, crash 500; never FastAPI's JSON). Every link and button has the focus ring.
6. ~~Add FastAPI `TestClient` tests~~ Done: every page returns 200 (`test_web.py`), an unshared collection gives 403 and a view-only share hides the edit controls (`test_web_sharing.py`), plus scanning (`test_web_scan.py`).

## Accessibility checks

Aim for WCAG AA, which means 4.5:1 contrast for text. `tests/test_contrast.py` checks every text/background pair the pages use, read from `tokens.css` (lowest: the blue View badge at 5.2:1; all domain chips are above 10:1), so a colour change that breaks contrast fails the tests. Test at 360 px width, and with the text zoomed to 200%.

## References

The design research was done on 2026-10-13. These licences were reported by the research agent:

- [Pico CSS](https://github.com/picocss/pico) (MIT)
- [Inter](https://github.com/rsms/inter) (OFL)
- [Radix Colors](https://github.com/radix-ui/colors) (MIT) and [Catppuccin](https://github.com/catppuccin/catppuccin) (MIT), used for palette ideas
- [OpenRift](https://github.com/openriftapp/openrift) and [PokéCollector](https://github.com/Git-Romer/pokecollector) are **AGPL**: use them for layout ideas only, never copy their code.

# Deck builder: more search filters, and ordinary printings only

Date: 2026-12-03. Status: **approved and built 2026-12-15**. Size: a small change.
One addition while building: a search matches any printing of a name but shows the ordinary one (`decks/cards.py::search`), because a few printings have tags the ordinary one lacks.

## Why

While building a deck, players hunt for cards by tribe/champion (tags), by curve slot
(energy) and by power. The builder's search only has a text box, a type menu, a sort and
"also show cards outside my Legend". The Cards page already filters by all of these, with
the same code (`browse.CatalogFilters`), so the builder only needs the controls.

The user also saw the builder's **price sort put a "random 20-cent card" first**. Cause
(found 2026-12-03): the builder shows one entry per card name (`decks/cards.py::one_per_name`),
and the printing it picks skips alternate arts and Metal but **not promo sets (OPP, PR, JDG)**,
which come first because they're listed as newer. Heimerdinger - Inventor is therefore shown
and sorted as its JDG judge promo ($388.05), while it looks like the ordinary OGN card
($0.27). The same flaw is why promo and special printings show up while building, which the
user asked to remove.

## Goals

1. **Filters panel in the builder (approach A, chosen by the user):** a folding "Filters"
   panel under the search, the same look as the Cards page's (`details.filter-panel`), open
   when a filter is on, with "Filters (n)" and a Clear link. It holds:
   - **Tag**: a menu of every tag (`browse.all_tags`, 136 on 2026-12-03).
   - **Energy** and **Power**: **two-handled sliders** (the user's choice), energy 0–12,
     power 1–4 (the catalog's ranges on 2026-12-03), with the chosen range shown as text
     ("Energy 2–5"). A handle left at its end of the track means "no limit on that side";
     both at the ends = no energy/power filter (so runes and battlefields, which have no
     energy, aren't hidden by an untouched slider).
   - The search still runs with the Search button, like today.
2. **Ordinary printings only in deck building:** every place the builder picks a printing
   for a name uses the ordinary one: not a promo set (OPP, PR, JDG), not a special printing
   (alternate art, overnumbered, signature, Metal …). Only when a name has no other printing
   is the promo/special one used (on 2026-12-03 that's never, except one Legend whose only
   printing counts as special). This applies to:
   - the builder's search and the Legend picker (`one_per_name`), which also fixes the
     price sort, since the price shown and sorted is then the ordinary card's;
   - deck imports (deck codes, links, TTS, text): a promo or special printing read from an
     import is saved as the ordinary printing of that name.

## Non-goals

- The Cards page keeps its number boxes (no sliders there) unless the user asks.
- No might slider, no rarity/set filters in the builder (not asked for).
- Saved decks aren't converted: none of the 3 saved decks holds a promo or special
  printing (checked 2026-12-03).
- No filtering as you drag (the Search button stays), no new routes.

## Anti-goals

- An untouched slider must never filter anything out.
- The search must still work without JavaScript (the sliders are plain
  `<input type="range">`, so they submit numbers even without the script).

## Approaches considered

- **A. Folding panel like the Cards page (picked):** consistent with a page users know,
  compact on phones, reuses `CatalogFilters` and the panel's CSS.
- B. Always-visible controls: quicker to reach, but a taller search area, worst on phones.
- C. Energy/power as clickable number buttons: best for filling curve gaps, but new code
  and a different model from the Cards page's ranges.

The user picked A, with sliders instead of number boxes.

## How (decided)

- `web/routes/decks.py::render_builder` passes `tag`, `energy_min/max` and `power_min/max`
  from the address into `CatalogFilters` (already parsed by `CatalogFilters.from_query`),
  after dropping a bound that sits at the slider's end. Kept in the `back` address, so a
  click on a card returns to the same filtered search.
- `deck_edit.html`: the panel; each slider is two overlapping range inputs plus a small
  script for the live "2–5" label and keeping the low handle ≤ the high one (the server
  also swaps reversed bounds, as `from_query` does).
- `one_per_name` prefers, in order: an ordinary printing in a non-promo set, then any
  non-special printing, then the first. The promo prefixes come from
  `catalog/match.py::PROMO_PREFIXES`.
- Imports map each read card id to `one_per_name`'s printing for its name.

## Left to the builder

- Slider styling (match `tokens.css`; colours must pass `tests/test_contrast.py`).
- Tests: the price-sort regression (Heimerdinger's ordinary printing chosen), promo/special
  never chosen when an ordinary exists, an untouched slider adds no bound, tag/energy/power
  filtering in the builder, imports saving the ordinary printing.

# Deck builder plan

**Goal:** build Riftbound decks in the app, save them, and browse a catalog of saved decks.
While building, every card shows **how many copies you own and how many you're missing**,
and the deck shows **what the missing cards cost** at TCGplayer prices.

Status: **researched, planned and built 2026-12-01** (all six steps below).

## 1. What the official rules say (researched 2026-12-01)

Sources: the Core Rules (rule 103, via the hyperlinked copy at jeff425.github.io, "effective
July 16th, 2026"), the official Tournament Rules PDF (updated 2026-10-09, sections 402, 403
and 601), Riot's Deckbuilding Primer, and the Rules Hub's "Constructed Format Legality"
section (updated 2026-11-23) for the ban list.

| Part | Rule | Source |
|---|---|---|
| Legend | Exactly 1 Champion Legend. Its domains (top-left symbols) are the deck's **Domain Identity**. | CR 103.1 |
| Chosen Champion | 1 Champion **unit** whose champion tag matches the Legend's tag (by tag, not name: a Jinx legend can take either Jinx champion). A Signature unit (Tibbers) can't be the Chosen Champion. | CR 103.2.a.2 |
| Main deck | **Exactly 40 cards** in constructed events, the Chosen Champion included (the core rules say "at least 40"; tournaments say exactly 40). | TR 402.1, 601.1.b |
| Copies | **At most 3 copies of a card name**, Chosen Champion included; different full names are different cards (3 "Yasuo, Remorseful" + 3 "Yasuo, Windrider" is fine). The limit covers **main deck and sideboard together**. | CR 103.2.b, 132.4; TR 601.1.c.3 |
| Signature cards | **At most 3 Signature cards in total** (any names), each with the Legend's champion tag. | CR 103.2.d |
| Domains | Every card must fit the Domain Identity; a two-domain card needs **both** domains in it. Colourless cards (all battlefields) fit any deck. | CR 103.1.b.1–4 |
| Runes | **Exactly 12** rune cards, of the Legend's domains. | CR 103.3, 161.2.a |
| Battlefields | **Exactly 3**, each with a **different name**. | TR 402.1, CR 103.4.c |
| Sideboard | **10 or fewer** cards, only cards that would be legal in the main deck. | TR 601.1.c.1–2 |
| Bans | A banned card may not be in a deck. Bans are by **name**, so they cover every printing. | TR 601.2.d |
| Set legality | Standard = OGS, OGN, SFD, UNL, VEN, RAD; a card from another set (promos) is legal when it has the same name as a Standard card. Every card in our catalog is from these sets or a reprint of one, so set legality needs no check today. | TR 601.2.a, 601.3 |
| Tokens | Made during play, never part of a deck (our catalog leaves them out already). | CR 180 |

### The ban list (Standard, 1v1; 2026-11-23)

15 cards (Called Shot; Draven, Vanquisher; Fight or Flight; Scrapheap (2026-03-31);
Stealthy Pursuer (2026-07-24); Ekko, Recurrent; Stacked Deck (2026-09-18); Riven, Broken
Blade; Zhonya's Hourglass; Stellacorn Herder; Nocturne, Horrifying; Rhasa the Sunderer;
Brynhir Thundersong; Dazzling Aurora; Baited Hook (2026-11-23)) and 7 battlefields (The
Dreaming Tree, Obelisk of Power, Reaver's Row (2026-03-31); The Arena's Greatest,
Aspirant's Climb (2026-07-24); Star Spring, Emperor's Dais (2026-11-23)). All 22 names were
checked against our catalog (2026-12-01): each matches. 2v2 has its own list (also Master
Yi, Wuju Bladesman); **we check 1v1 Standard only**.

Two sources disagree on small things (the 2v2 list, regional lists for Korea and China);
neither affects 1v1 Standard.

## 2. What other deck builders do (looked at 2026-12-01)

**Piltover Archive** (`/deckbuilder`, `/decks`): sections Legend, Runes "12/12", Battlefields
"3/3", Main Deck "40/40", Sideboard "8/10"; banned cards marked **BANNED** inside the list;
a deck shows **Legal / Illegal**; rulesets "Competitive" (enforced) and "Casual"; visibility
**Draft** (only you, may be incomplete), **Private** (link only) and **Public** (in the deck
library, must be legal); a "calculate runes" button; deck value; export (text, deck code,
Tabletop Simulator); a **Collection** tab on the deck. The deck library filters by Legend,
domain, set, legality and last update, sorted by trending.

**riftbound.gg** (`/builder/`): the builder is drawn by JavaScript, so our fetcher couldn't
see its layout; it links "Build Decks" and "Track Collection" together, so it also ties
decks to a collection. Its robots.txt blocks AI crawlers on `/decks/`, so we didn't look further.

**What we take:** the section counters (`40/40`), BANNED marks, Legal/Illegal with the
reasons spelled out, the Legend first, the legal-only card search, public/private decks and
a filterable deck library, plain-text export. **What we add**, because our users are
collectors: owned/missing per card and the price of the missing cards, for your own decks
and for anyone's public deck. **What we leave out (for now):** deck codes and Tabletop
Simulator export (formats we'd have to reverse-engineer), likes, guides and matchups.

Importing from other sites (deck codes, links) was added later: [deck-import-plan.md](deck-import-plan.md).

**Added 2026-12-01 (asked for by the user):**
- **Neeko decks.** "Neeko, Blending In" (RAD-167) says "If Neeko is in your deck, choose 3 different legends in addition to your starting legend. (Different means none match names.)"
  - With Neeko in the main deck or sideboard, the deck's **Extra Legends** section must hold exactly 3 Legends with different names, none of them the starting Legend's (a community ruling).
  - Without Neeko, the section must be empty.
  - Extra Legends are outside the deck: they don't count towards the 40, copy limits or Domain Identity.
  - A blog reports an errata to "up to 3". It isn't confirmed, and we follow the card (and the user): exactly 3.
- **Builder search.**
  - It always searches rules text too.
  - A click on a card adds one copy where it goes: the main deck, the runes or the battlefields. A Legend becomes the Legend.
  - Right-click (or press and hold on a phone) opens a menu: Add a playset (3), Add to sideboard, Make Chosen Champion (when valid), Add as extra Legend (Neeko decks), Card details.

## 3. Decisions (made while planning; change any of them by asking)

1. **Ownership counts by name, not printing.** A deck needs "3 Jinx, Rebel"; any printing is
   legal, so a Metal or alternate-art copy counts as owned. Same rule as `key_cards.py`.
2. **Ownership is always the viewer's own collection**, also on someone else's public deck
   ("could *I* build this?").
3. **Missing cost = missing copies × the cheapest printing and finish of that name**
   (`key_cards.cheapest_by_name`): the cheapest way to finish the deck. Missing cards with
   no price are **counted and shown** ("2 cards have no price"), never treated as $0.
4. **A deck can be saved while illegal** (like Piltover's Draft), so you can build it over
   several visits. The page shows **Legal** or the list of problems; the deck library can
   filter to legal decks.
5. **Private or public.** Private (default): only you. Public: every signed-in user sees it
   in Decks → Community and can copy it. Collection shares don't affect decks.
6. **Only the owner edits.** Others can copy a public deck and change their copy.
7. **Constructed rules only** (exactly 40), no casual ruleset: one set of rules is easier to
   explain; the problems list already tells a casual player what's off.
8. **The ban list is a committed data file** (`src/riftbound_card_db/decks/banned.json`, with
   dates and the source link). Bans change a few times a year; updating it is a one-line
   change. `deck bans` checks every name against the catalog and fails on a name it can't
   find (a typo would silently stop a ban working).
9. **Stored in `collection.db`** (user data, never rebuilt): tables `saved_decks` and
   `saved_deck_cards` (schema v8). "Saved" in the names keeps them apart from the
   planned tournament decks (`decks.db`, `docs/top-decks-plan.md`).
10. **Card ids are stored, per section** (the printing you picked, so the deck shows that
    picture), but every rule and ownership count goes by name.
11. **Server-rendered**, like the rest of the app: + / − are ordinary forms. A small script
    sends them in the background and swaps in the updated deck panel, so the page doesn't
    jump; without JavaScript the forms still work (full page reload).

## 4. Design

### Data (`collection.db` schema v8)

```sql
saved_decks(id, user_id → users, name (1–60 chars), description (≤ 2,000), public 0/1,
            created_at, updated_at)
saved_deck_cards(deck_id → saved_decks, section, card_id, quantity 1–99,
                 PRIMARY KEY (deck_id, section, card_id))
-- section ∈ legend, champion, main, battlefield, rune, sideboard
```

`delete_user` deletes a user's decks; the admin schema graph gets a cross-file line
`saved_deck_cards.card_id → catalog cards.id`.

### Code

- `decks/rules.py` (pure, no files): `check_deck(cards_by_section, info, champion_names,
  banned) -> list[Problem]`, every rule in section 1, each problem a sentence with the fix
  ("Main deck: 38 of 40 cards; add 2."). `SECTION_TYPES` says which card types go where.
- `decks/banned.py` + `banned.json`: `load_banned()` (a bad file is a `PipelineError`),
  `check_names(ban_list, catalog_names)`.
- `decks/cards.py`: reads what the rules need from `catalog.db` (type, supertype, domains,
  tags, energy, deck name) and the champion names.
- `decks/text.py`: export as a sectioned list (`Legend:`, `Champion:`, `Main Deck:`,
  `Battlefields:`, `Runes:`, `Sideboard:`; the format Riot's Top Decks articles use), and
  import of the same (headers optional: a card without one goes where its type says).
  Lines are read by `bulk.read_line` and matched by `bulk.match_lines`; any line that isn't
  an exact name or code stops the import with every bad line listed.
- `decks/summary.py`: per name: needed / owned / missing / cheapest price; totals; energy
  curve, type and domain counts.
- `collection/decks.py`: storage with the permission checks (owner edits; owner or public
  views; another user's private deck is the same `NotFound` as no deck), create / rename /
  change copies / set Legend and Champion / replace all cards / copy / delete / list.
- Web `web/routes/decks.py`: `/decks` (yours + community, filters), `/decks/new` (pick a
  Legend, or paste a list), `/decks/{id}` (view), `/decks/{id}/edit` (the builder),
  `/decks/{id}/export.txt`; POSTs for cards, details, copy and delete (all `SameOrigin`).
- CLI `deck list | show ID | import FILE --name N | export ID | bans` (all with `--user`).

### The builder page

Left: card search (name, type, energy; **only cards your Legend allows**, untick to see all;
one entry per card name), each with its picture, "own N", in-deck count and + / −. A
champion unit with the Legend's tag also gets "Make Chosen Champion". Right: the deck
panel: Legend and Champion, then Main deck `n/40`, Battlefields `n/3`, Runes `n/12`
(6/6 to start), Sideboard `n/10`; each row shows quantity, name,
owned/missing and BANNED where it applies; under it Legal or the problems, then "Missing:
N cards, $X" and the energy curve.

**Changed 2026-12-15 (asked for by the user):** the search starts in set order; the Main deck
counts `n/39` with the Chosen Champion apart; a wrong card count is shown only by its counter; the
how-to texts are gone; runes aren't counted as owned or missing; and "Calculate Runes"
replaces "Split runes evenly" (an even split is now only the starting point). The search scrolls
infinitely like the Cards page, and a card in the deck has − n + under its picture.
A new deck goes Legend → Chosen Champion → cards → battlefields (their own tab, opened when the
main deck is full); runes are only in the deck panel; other champions' Signature cards are hidden.

## 5. Validation and failure paths

| What goes wrong | What the user sees |
|---|---|
| Card id not in the catalog (old link, edited form) | `PipelineError`: "… is not in the card catalog" + fix; nothing saved |
| A rune into the main deck, a Legend into runes … | refused with "Runes go in the rune deck" |
| Imported line that matches no card, or only a close name | the import stops and lists **every** such line with "Did you mean …?" |
| `banned.json` damaged or missing a field | `PipelineError` naming the file and field |
| A banned name that matches no catalog card | `deck bans` fails and names it |
| Another user's private deck id | 404, same as a deck that doesn't exist |
| No prices.db | prices show "no price", the missing count still shows |

## 6. Success criteria (measurable)

- `check_deck` has a test for every rule in section 1 (a legal deck passes; each broken rule
  gives exactly its problem).
- Export → import gives the same deck (test).
- Owned / missing / cost are right on a hand-worked example, including a name owned in two
  printings and a missing card with no price (test).
- Another user's private deck can't be read, changed, copied or exported (tests).
- The builder answers a + / − in under 0.3 s on the live catalog.

## Steps

1. Rules, ban list and catalog reads (`decks/`), with tests.
2. Storage: schema v8 + `collection/decks.py`, with tests.
3. Text import / export and the ownership summary.
4. Web pages and the nav entry.
5. CLI `deck`.
6. Docs: README, CLAUDE.md, `database-schema.md`, `code-guide.md`.

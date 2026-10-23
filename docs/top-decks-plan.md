# Top decks plan (tournament decklists)

**Goal:** the app recommends top tournament decks to a user based on the expensive "key
cards" they already own. `collection/key_cards.py` (built) works out the user's key
cards. This plan covers the other half: **getting recent top decklists from larger
tournaments and matching their cards to our catalog.**

Status: **planned**, researched 2026-10-23; open questions answered the same day. Nothing built yet.

## Where decklists are published

| Source | What it has | Format / access | Terms / robots | Verdict |
|---|---|---|---|---|
| **[TopDeck.gg](https://topdeck.gg/docs/tournaments-v2) API v2** | Community events run on TopDeck: CCS $25k Invitational Qualifiers, Showdown Series, $10k cash events, online showdowns. Per event: name, start date, format, top cut, location; per player: standing, wins/losses/draws, `leader` (the Legend) and `decklist` / `deckObj` | **Public JSON API.** Free key from an account, sent in the `Authorization` header. `POST /v2/tournaments` with `game: "Riftbound"`, `format: "Constructed"`, `last` (days), `participantMin`, `columns: [... "decklist"]` | Free; **must show a visible credit and link to TopDeck.gg**. 100 requests/min (bulk queries lower), `429` + `Retry-After`. robots.txt allows everything | **Recommended** |
| **Riot "Top Decks" articles** ([playriftbound.com](https://playriftbound.com/en-us/news/organizedplay/los-angeles-top-decks/)) | The official Regional Qualifiers (LA: about 2,100 players). Top 8 + about 33 "Best-of" lists (36 distinct for LA), full lists: Legend, Champion, main deck with counts, battlefields, runes, sideboard | **HTML only**, plain text lists. No player count, no placements beyond the winner, no deck codes. One article per RQ, a few weeks apart | robots.txt allows everything. Riot's "Legal Jibber Jabber" policy allows free, non-commercial fan projects with a notice | Second source, later (see open questions) |
| [RiftWatcher](https://riftwatcher.com/decks/) | 5,827 lists from 111 events (Nov 2025 – Oct 2026), placements and records | HTML only, no API | No terms stated. **Its own data comes from TopDeck.gg** | Skip: go to the source |
| [RiftDecks](https://riftdecks.com/) | About 100k lists, many local events | HTML only, blocks our fetcher (403) | robots.txt **says scraping is not permitted** and blocks AI crawlers | Do not use |
| [Mobalytics](https://mobalytics.gg/riftbound/tournaments) | RQ results with Top 8 and Best-of lists, Day 1/2 conversion | HTML only, blocks our fetcher (403) | Not checked (unverified) | Skip |
| [riftbound.gg](https://riftbound.gg/tier-list/) | Tier list, deck builder, community decks | HTML only | robots.txt blocks AI crawlers and slows SEO bots on `/decks/`, `/tournaments/` | Skip |
| [Piltover Archive](https://piltoverarchive.com/decks) | 76k+ community decks, some tagged with RQ results | HTML; `/api/` disallowed in robots.txt | Not checked | Skip |
| Riot / carde.io event platform | Runs official events (standings, pairings) | **No public API found** (a developer asked on carde.io's forum; no answer shown) | — | Not available |

**Why TopDeck.gg:** it is the only source with a documented API, it returns structured
JSON (so no HTML parsing that breaks when a page changes), it filters by game, format,
date and size on the server, and its terms are explicit (free, with credit). It is also
what RiftWatcher uses, which suggests the data is good enough for this.

**What it misses:** the official Riot Regional Qualifiers, the biggest events, do not
appear to run on TopDeck (none of the RQs appeared in RiftWatcher's TopDeck-based list;
unverified). The Riot articles fill that gap, but only as HTML. See open questions.

## Legal and courtesy notes

- **Credit:** every page that shows decks says "Tournament decklists from TopDeck.gg"
  with a link (a TopDeck requirement). The app already credits tcgcsv the same way.
- **Riot notice:** the README/footer gets Riot's Legal Jibber Jabber line ("… was created
  under Riot Games' "Legal Jibber Jabber" policy using assets owned by Riot Games. Riot
  Games does not endorse or sponsor this project."). This applies to the card images we
  already show, so it's worth adding anyway.
- **API key:** `TOPDECK_API_KEY` in `.env` (gitignored), like the Google keys; added to
  `.env.example`. **Never written into the raw folder or manifest.**
- **Gentle use:** one fetch per run, at most daily; on `429`, wait for `Retry-After` once,
  then fail with a fix. Send `prices.USER_AGENT`.
- **Player names:** TopDeck shows them publicly, but the recommendation doesn't need them,
  so `decks.db` doesn't store them (they stay in the raw reply only).
- **No scraping** of sites whose robots.txt or terms forbid it (RiftDecks).

## What "top deck" means

- **Event:** format `Constructed` (not 2v2, Sealed, Trios), **at least 64 players**,
  started in the **last 60 days**. 64 players means about 6 Swiss rounds, so a top-8 finish
  says something about the deck. 60 days keeps roughly one meta (bans on 2026-09-18,
  Vendetta's release); both are constants with a comment, and CLI options.
- **Player count:** TopDeck has no player-count field in its responses; we use the number
  of rows in `standings` (and also pass `participantMin` so the server filters first).
- **Deck:** **standing 1–8** (top 8) with a legal list: one Legend, 40 main-deck cards
  including the Champion, 3 battlefields, 12 runes. Anything else is skipped with a
  warning (RiftWatcher does the same).
- **A deck's key cards:** each distinct card name in the deck (Legend, Champion, main deck,
  battlefields) whose **cheapest** printing and finish costs ≥ $10, using
  `key_cards.cheapest_by_name` (same rule as the user's side, so both sides compare the
  same thing). Runes are never key cards. The sideboard is left out (see open questions).
  Key cards are worked out **when asked**, never stored, because prices change daily.

## Design (same rules as the catalog and prices: raw kept, rebuilt from it)

1. **`catalog/decks.py`: `fetch_decks(raw_root, api_key, client=None) -> Path`**
   - One `POST /v2/tournaments` (game, format, `last=DAYS`, `participantMin=MIN_PLAYERS`,
     `columns` with standing, wins, losses, draws, `decklist`, `leader`). Saves the reply
     untouched to `data/raw_decks/<UTC time>/tournaments.json` plus `manifest.json` (sha256
     of each file, the query sent without the key, fetch time). If the bulk query turns
     out to leave out decklists, fall back to `GET /v2/tournaments/{TID}` per event (about
     10–30 requests, well under the limit).
   - Empty reply, `401` (bad key), `429` → `PipelineError` with a fix
     ("Check TOPDECK_API_KEY in .env: see docs/top-decks-plan.md").
2. **`read_raw_decks(raw_dir) -> list[RawEvent]`**: parses each standing's list into
   sections and `(quantity, name)` lines. **The exact Riftbound `decklist` / `deckObj`
   format isn't documented** (the docs only show Magic's `~~Commanders~~` text and an empty
   `deckObj`), so step 1 starts by fetching one real event and saving it as a test fixture.
   Prefer `deckObj` (structured) and fall back to the text.
3. **Matching** (below), then **`build_decks(raw_dir, decks_db, catalog_db, allow_shrink)`**
   writes `data/decks.db` into a `.tmp` file + `os.replace`, like `build_prices`.

### `data/decks.db`

Separate from `catalog.db` (changes when a set comes out), `prices.db` (daily) and
`collection.db` (user data, never rebuilt).

- `events(event_id TEXT PRIMARY KEY, source, name, start_date, format, players, url)` —
  `event_id` is `topdeck:<TID>` so a second source can be added later without clashes.
- `decks(deck_id INTEGER PRIMARY KEY, event_id, standing, legend, wins, losses, draws)`
- `deck_cards(deck_id, section, quantity, written_name, deck_name)` with `section` in
  `legend`/`champion`/`main`/`battlefield`/`rune`/`sideboard` (`CHECK`ed). `written_name` is
  the text as published; `deck_name` is our catalog name (`key_cards.deck_names` spelling),
  `NULL` when unmatched.
- `deck_info(raw_dir, raw_sha256, built_at, unmatched_lines)`

Card **names**, not card ids: a decklist means "any printing of this card", which is exactly
how `key_cards.py` groups the user's cards. A page that wants a picture can take the first
id from `CardMatcher.cards_for_printed_name` (best guess first).

### Matching cards to the catalog

Decklists name cards, never set codes or ids (Riot writes "1 Darius, Trifarian",
"Rengar, Pridestalker"; the catalog has "Darius - Trifarian"). So:

1. **`CardMatcher.cards_for_printed_name(text)`**: exact match on the name without its
   `(Metal)` tag, letters only, so `, ` vs ` - ` and case don't matter. This should match
   nearly everything and is a dictionary lookup.
2. **`close_printed_names(text, cutoff=0.9)`** for spelling slips (stricter than OCR's 0.8,
   because a typed list is cleaner and a wrong match would change a recommendation). Each
   close match is printed as a warning ("'Ferous Forerunner' read as 'Ferrous Forerunner'").
3. Otherwise **unmatched**: the line is kept with `deck_name NULL`, the build prints every
   unmatched name with how many decks use it, and `decks --unmatched` lists them again.
   An unmatched card can't be a key card, so the deck is still usable, but its page says
   "1 card not in our catalog".
   - If **more than 2% of all lines** are unmatched, the build fails: almost certainly a new
     set the catalog doesn't have yet. Fix: "Run `uv run riftbound-card-db update`, then
     `decks` again."

`cards_for_set_number` and `cards_for_full_name` don't fit: lists have no codes, and full
names include the printing tag, which lists never have.

### Safety checks

- Empty download → validation error.
- **Shrink:** events naturally fall out of the 60-day window, so a "10% fewer rows" rule
  would fire on a quiet week. Instead, the build refuses (without `--allow-shrink`) when
  an event that's in the current `decks.db` and still inside the new window is missing
  from the new download: events don't un-happen, so that means a bad reply.
- A deck with an illegal shape is skipped with a warning, never guessed at.

## Recommendation score (later step, sketch only)

For each top deck: its key cards with copies needed, the user's owned copies per name
(from `key_cards.py`), and the cheapest price.

- **Owned share** = Σ min(owned, needed) × price / Σ needed × price — how much of the
  deck's expensive part the user has, weighted by price so a $60 card counts more than a $10 one.
- **Cost to finish** = Σ max(needed − owned, 0) × cheapest price, over key cards only.
- Sort by owned share, then cost to finish; show standing, event and date, and say
  "you own 4 of 6 key cards; about $38 to finish". Group identical Legends so one archetype
  doesn't fill the page.

## CLI

- `uv run riftbound-card-db decks` — fetch + validate + build `decks.db`
  (`--days 60 --min-players 64`, `--allow-shrink`, `--source snapshot` offline from
  `data/snapshot/decks/`, `--unmatched` to list unmatched names).
- `update` runs it at the end after prices (`--no-decks` skips it). Without
  `TOPDECK_API_KEY`, `update` prints a one-line note and carries on; `decks` itself fails
  with the fix.
- Later: `uv run riftbound-card-db top-decks [--user U]` prints the recommendations.

## Tests (no network)

- `fetch_decks` with `httpx.MockTransport`: sends the key and User-Agent, saves the raw
  reply and manifest, the manifest has no key, `401`/`429`/empty reply → `PipelineError`.
- `read_raw_decks` on the saved real fixture: sections, quantities, a 40-card main deck;
  an illegal deck is skipped with a warning.
- Event filter: format, player count from standings, date window, top 8 only.
- Matching: ", " vs " - " spelling, a tagged printing in the catalog, a close name (warned),
  an unmatched name kept as `NULL`, over 2% unmatched → error (uses `small_catalog_db` style
  fixtures from `conftest.py`).
- `build_decks`: atomic replace, missing-event shrink refusal, `--allow-shrink`.
- Deck key cards with a fake prices.db: runes excluded, cheapest printing used, unpriced
  names never key cards.
- CLI end to end through `cli.main`: `decks --source snapshot`, `update` without a key.

## Steps

1. Get a TopDeck key; fetch one real Riftbound event by hand and save it as
   `tests/data/topdeck_event.json` (trimmed). Record the real `decklist`/`deckObj` format here.
2. `fetch_decks` + `read_raw_decks` + tests.
3. Matching + `build_decks` + `decks.db` + the `decks` command + tests.
4. Hook into `update`, `.env.example`, credits (TopDeck link, Riot notice).
5. Deck key cards + the recommendation score + `top-decks` command.
6. Web page (later, its own plan): "Decks you're close to" using the design tokens.
7. Docs: README command table, CLAUDE.md, `docs/database-schema.md` (decks.db).

## Decisions (2026-10-23, answered by the user)

1. **Official RQs:** yes, add Riot's "Top Decks" articles as a second source, after TopDeck works
   (HTML only: parse the saved page, or paste lists into a text file by hand). Their lists are
   "Top 8 + Best-of", not ranked, and have no player count.
2. **Thresholds:** 64+ players, last 60 days, top 8, as planned.
3. **Sideboard:** sideboard cards do **not** count toward a deck's key cards.
4. **Banned cards:** skip any deck containing a card banned since the event, entirely. Keep a
   small hand-kept ban list (starting with Ekko, Recurrent and Stacked Deck, banned 2026-09-18).
5. **Account:** the user will create a TopDeck.gg account for the free API key.

## Unverified

- The Riftbound `decklist` text / `deckObj` structure from TopDeck (docs show only Magic).
- Whether the bulk `POST /v2/tournaments` returns decklists for every event, and its exact
  (lower) rate limit.
- That official RQs are absent from TopDeck.
- Whether a `participantMin` filter counts registered or finishing players.
- Mobalytics' terms.

## Sources

- [TopDeck.gg API v2 docs](https://topdeck.gg/docs/tournaments-v2) (checked: `Riftbound` game string, formats, `leader`, `decklist`/`deckObj`, 100 req/min, credit requirement)
- [TopDeck.gg webhooks docs](https://topdeck.gg/docs/webhooks) ("free to use, same as the API"; credit and link required)
- [TopDeck.gg robots.txt](https://topdeck.gg/robots.txt) (allows all)
- [Riot: Los Angeles' Top Decks](https://playriftbound.com/en-us/news/organizedplay/los-angeles-top-decks/) and [Utrecht's Top Decks](https://playriftbound.com/en-us/news/organizedplay/utrechts-top-decks/) (checked: text lists, no placements or player counts)
- [playriftbound.com robots.txt](https://playriftbound.com/robots.txt) (allows all)
- [Riot Games legal / Legal Jibber Jabber](https://www.riotgames.com/en/legal)
- [RiftWatcher decks](https://riftwatcher.com/decks/) and [about](https://riftwatcher.com/about/) (data from TopDeck.gg)
- [RiftDecks](https://riftdecks.com/) and its [robots.txt](https://riftdecks.com/robots.txt) (scraping not permitted)
- [Mobalytics Riftbound tournaments](https://mobalytics.gg/riftbound/tournaments) and [LA RQ](https://mobalytics.gg/riftbound/tournaments/los-angeles-regional-qualifier) (about 2,100 players; page blocked our fetcher)
- [riftbound.gg tier list](https://riftbound.gg/tier-list/) and [robots.txt](https://riftbound.gg/robots.txt)
- [Piltover Archive decks](https://piltoverarchive.com/decks) and [robots.txt](https://piltoverarchive.com/robots.txt)
- [carde.io forum: third-party integration inquiry](https://community.carde.io/p/third-party-app-integration-inquiry-riftbound-organized-play-platform) (no public API found)
- [TurnZero HQ: best cards from top 8 decks](https://turnzerohq.com/riftbound/best-riftbound-cards) (LA RQ context)

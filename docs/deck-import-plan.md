# Deck import plan: decks from other sites

**Goal:** a deck built on another Riftbound site can be brought into ours in one paste, and
one of our decks can be taken to another site the same way.

Status: **researched, decided and built 2026-12-01.** It adds to the deck builder
([deck-builder-plan.md](deck-builder-plan.md)), which could already read pasted text lists.

## 1. What other sites do (looked at 2026-12-01)

| Site | Import | Export |
|---|---|---|
| **Piltover Archive** | deck code, text list | deck code (in its `/deckbuilder?code=` links and "Code" button), text, Tabletop Simulator |
| **Aethos** | one "paste a deck" box: Piltover Archive codes, text lists, and links from Piltover Archive, Riftbound.gg, Mobalytics and Riftbound Zone; shows the list before saving. For RiftMana and RiftDecks it tells you to copy the code or list | code, text, a PDF registration sheet, an image |
| **Riftbound Zone** | "paste a deck code or a text list … the format is detected automatically" | list, code, image, proxies, share link |
| **Riftwatch** | "Import code or list" | code |
| **riftbound.gg, riftbound.one** | drawn by JavaScript; riftbound.gg's robots.txt asks robots not to read deck pages, so we didn't look further | |

**The deck code** is Piltover Archive's open format (npm `@piltoverarchive/riftbound-deck-codes`,
version 1.5.0, Apache 2.0, adapted from Riot's Legends of Runeterra codes). Aethos calls it
"the deck codes most Riftbound deck sites use". Its source is the specification:

- base32 (letters A–Z and 2–7, no padding) of bytes. The first byte is `format 1 << 4 | version`, and versions 1–6 exist.
- The main deck, then the sideboard, are grouped by copy count, then by set and variant. Each card number is an unsigned LEB128 varint, and set and variant are one byte each.
  - v1–v4 walk counts 12 (sideboard: 3) down to 1.
  - v5 lists only the counts used, which allows "any number of Spiderling".
- The number kinds are plain `007`, rune `R01` (v4+) and special `SP1` (v5+), told apart by a flag byte.
- v3+ ends with the Chosen Champion. v6+ adds extra Legends (Neeko decks).
- Sets: OGN 0, OGS 1, ARC 2, SFD 3, UNL 4, VEN 5, RAD 6. Variants: none 0, `a` 1, signed 2, `b` 3.
- **A code has no sections.** The Legend, runes, battlefields and Chosen Champion all ride in the "main deck". On a real Piltover Archive deck (`decks/view/4884f2cd-…`), the main list holds 56 cards: 1 Legend, 40 with the champion, 3 battlefields and 12 runes. The champion is *also* named in the trailer.

**Piltover Archive deck pages** (`/decks/view/<id>`) are public, and its robots.txt allows
them (it disallows `/api/`). Each page has the deck's code in its "Build" link,
`/deckbuilder?code=…`, exactly once. **Its text export** is "quantity name" lines in blank-line
groups without headers, which our importer already read. **Its Tabletop Simulator export** is
one line of codes, one per copy: `OGN-265-1 OGN-246-1 …`.

## 2. Decisions

1. **One import box** (like Aethos and Riftbound Zone): paste a deck code, a link or a list,
   and the text decides which (`decks/importing.py`).
   - A link starts with `http(s)://` or names piltoverarchive.com.
   - A code is one upper-case word of code letters, at least 20 long, with no spaces, whose first byte is format 1 and a version from 1 to 6.
   - Anything else is a list. A card name never looks like a code.
2. **Our own decoder and encoder in Python** (`decks/code.py`), written from the library's
   source, not a JavaScript dependency (the project is Python only). It is checked on the real
   deck above: it decodes to the page's contents, and re-encoding gives the same string byte
   for byte. It is also checked on the library README's example.
3. **The champion's copy inside the main list is taken out** on import, as on Piltover
   Archive. Cards are sorted into sections by type. On export, the champion's copy goes back in.
4. **Links: Piltover Archive only.**
   - A `/deckbuilder?code=` link holds the code, so nothing is downloaded.
   - For `/decks/view/<id>`, the server downloads that one page and takes the one code in it. The address is rebuilt from the id, never the pasted link, so a pasted link can't make our server call anything else (no request forgery). There is a 10 s limit and a 3 MB limit.
   - For other sites, the message names the site and says to copy its deck code instead. Their pages are drawn by JavaScript or closed to robots, and their codes work anyway.
5. **What can be read is imported; the rest is fixed by hand** (changed 2026-12-01, asked for
   by the user; at first nothing was saved unless everything matched). The pieces that can't be read are kept with the deck and listed in the builder, where the owner corrects each line or drops it:
   - a misspelt list line, with "Did you mean …?";
   - a bad quantity;
   - a card a code has that our catalog lacks, as "3 OGN-500";
   - a code cut off or with a wrong letter. Every card before the damage is kept, and a note says the rest is missing.

   Only an import where *nothing* can be read is refused. A newer code (version 7) is refused outright, since nothing in it can be trusted.
   Neeko's extra Legends (v6) are read into the deck's extra Legends.
6. **Export: "Deck code" on every deck page** with a Copy button, and `deck code ID` in the CLI.
   - We write versions 3, 4 or 5 exactly as the library chooses them.
   - A promo printing (OPP, PR and JDG aren't in the format) is written as another printing of the same name.
   - A name with no codable printing is named in a message instead of a code.
7. **Tabletop Simulator lines** are read by the text importer (`text.tts_lines`).

## 3. Failure paths

| What goes wrong | What the user sees |
|---|---|
| A code cut off when copying, or with a wrong letter | the cards before the damage are imported; the builder says the code was cut off (or which letter was wrong) and gives a box to type the missing cards |
| A code from a newer library (version 7) | refused: it names the version; run `update` or paste the list |
| An unknown set or variant inside a code | read up to there, like a cut-off code |
| A code or list with cards our catalog lacks | the rest is imported; each missing card is a line to fix ("3 OGN-500") |
| A list line that's misspelt | the rest is imported; the line waits in the builder with "Did you mean …?" |
| Nothing at all can be read | refused, every bad line named |
| A link to another site | "We can't read deck links from Riftbound.gg … copy its deck code" |
| A Piltover Archive page that's private, gone, unreachable or changed | 404 → "no deck at that link"; timeouts → try again or paste the code; no code found → paste the code |

## 4. Success criteria (tests in `tests/test_deck_code.py`, `test_web_decks.py`, `test_cli.py`)

- The real Piltover Archive code decodes to the deck its page shows, and re-encodes to the same string.
- Every card in our catalog from a codable set (1,406 on 2026-12-01) round-trips: our id → code → our id.
- deck → code → deck gives the same deck, the Chosen Champion included.
- Damaged codes, unknown cards, other sites' links and look-alike addresses (`piltoverarchive.com.evil.example`) are refused with a message.
- Imported from the real link on 2026-12-01, the deck showed the 5 banned cards Piltover Archive also marks.

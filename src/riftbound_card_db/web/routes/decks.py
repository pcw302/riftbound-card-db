"""Decks: the deck list (`/decks`), a new deck (`/decks/new`), the deck page (`/decks/{id}`),
the builder (`/decks/{id}/edit`) and the forms that change a deck (docs/deck-builder-plan.md).

Every change is an ordinary form POST (Post/Redirect/Get), so the pages work without
JavaScript. The builder's small script sends the + / − forms in the background with the
header `X-Deck-Panel: 1`; then the answer is just the updated deck panel, which the script
swaps in, so the card search doesn't reload and lose its place.

Endpoint names start with `deck_` because `url_for` looks them up across every router.
"""

import sqlite3
from dataclasses import dataclass, replace
from typing import Annotated
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from riftbound_card_db.catalog import browse
from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.catalog.prices import card_prices
from riftbound_card_db.collection import db, decks
from riftbound_card_db.decks.cards import DeckCatalog, basic_runes, load_deck_catalog, one_per_name, search
from riftbound_card_db.decks.rules import (
    DECK_CARD_TYPES, LIMITED_SECTIONS, MAIN_DECK_SIZE, MAX_COPIES, champion_tags, copies_of, count, default_section,
    fits_domains, has_tag, is_banned,
)
from riftbound_card_db.decks.summary import owned_by_name, runes_by_power, split_runes
from riftbound_card_db.decks import links
from riftbound_card_db.decks.code import deck_code
from riftbound_card_db.decks.importing import read_deck
from riftbound_card_db.decks.text import export_text, read_lines
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError
from riftbound_card_db.web import deck_view
from riftbound_card_db.web.deps import AppState, Database, SameOrigin, SignedIn, State, User, page, templates

router = APIRouter(prefix="/decks")

SEARCH_PAGE_SIZE = 48  # cards per page of the builder's search (rows of 2, 3, 4 and 6)
# The search has two tabs: cards (with this type menu) and battlefields. Runes are only changed
# in the deck panel, which always lists the Legend's runes (asked for by the user, 2026-12-15).
BUILDER_TYPES = ["Unit", "Spell", "Gear", "Legend"]
BUILDER_SORTS = {"set": "Set", "energy": "Energy", "name": "Name", "price": "Price"}  # the first is the default
# The filter panel's sliders: {stat: (lowest, highest)}, the numbers printed on cards (2026-12).
# A handle at its end means "no limit", so a new set's 13-energy card is still found.
SLIDERS = {"energy": (0, 12), "power": (1, 4)}
CHANGES = ("add", "remove", "playset")  # playset: make it 3 copies (the right-click menu)


# --- The deck list ---------------------------------------------------------------------------


@router.get("")
def deck_list(request: Request, st: State, user: SignedIn, con: Database) -> Response:
    query = request.query_params
    tab = "community" if query.get("tab") == "community" else "mine"
    text = query.get("q", "").strip()[:100]
    legal_only = query.get("legal") == "1"
    found = decks.my_decks(con, user.id) if tab == "mine" else decks.community_decks(con, user.id)
    listings = deck_view.deck_listings(st.paths, st.config.pictures, con, user.id, found)
    if text:  # a deck's name, its Legend's name or its owner's name
        wanted = text.casefold()
        listings = [li for li in listings if wanted in li.deck.name.casefold() or wanted in li.deck.owner_name.casefold()
                    or (li.legend is not None and wanted in li.legend.name.casefold())]
    if legal_only:
        listings = [li for li in listings if li.legal]
    if query.get("sort") == "cost":  # cheapest to finish first: what can I build?
        listings.sort(key=lambda li: (li.summary.missing_cost, li.summary.unpriced_missing))
    return page(request, "decks.html", user, active="decks", tab=tab, listings=listings, text=text,
                legal_only=legal_only, sort=query.get("sort", ""), deleted=query.get("deleted") == "1")


# --- A new deck --------------------------------------------------------------------------------


def render_new(request: Request, st: AppState, user: User, *, error: str | None = None, text: str = "",
               name: str = "", status_code: int = 200, show_import: bool = False) -> Response:
    catalog = load_deck_catalog(st.paths.catalog_db)
    found = one_per_name(browse.find_cards(st.paths.catalog_db, browse.CatalogFilters(type="Legend")), catalog)
    found.sort(key=lambda c: catalog.cards[c.card.id].name.casefold())
    legends = [(c.card, st.config.pictures.grid(c.card)) for c in found]
    return page(request, "deck_new.html", user, status_code=status_code, active="decks", legends=legends,
                error=error, text=text, name=name, show_import=show_import or bool(text or error))


@router.get("/new")
def deck_new(request: Request, st: State, user: SignedIn) -> Response:
    # ?import=1 (the Decks page's "Import deck") opens the import box straight away.
    return render_new(request, st, user, show_import=request.query_params.get("import") == "1")


@router.post("/new", dependencies=[SameOrigin])
def deck_create(request: Request, st: State, user: SignedIn, con: Database,
                legend: Annotated[str, Form()], name: Annotated[str, Form()] = "") -> Response:
    """Start a deck from a Legend, with an even rune deck of its domains (the Primer's 6 / 6
    start; "Calculate Runes" or + / − change it later)."""
    catalog = load_deck_catalog(st.paths.catalog_db)
    card = catalog.cards.get(legend)
    if card is None or card.type != "Legend":
        return render_new(request, st, user, error="Choose a Legend from the list.", name=name, status_code=400)
    runes = split_runes(card.domains, basic_runes(st.paths.catalog_db))
    try:
        deck_id = decks.create_deck(con, user.id, name.strip() or f"{card.name} deck"[:decks.NAME_LIMIT], catalog,
                                    {"legend": {card.id: 1}, "rune": runes})
    except PipelineError as exc:
        return render_new(request, st, user, error=f"{exc.message} {exc.fix}", name=name, status_code=400)
    return RedirectResponse(f"/decks/{deck_id}/edit", status_code=303)


@router.post("/import", dependencies=[SameOrigin])
def deck_import(request: Request, st: State, user: SignedIn, con: Database,
                text: Annotated[str, Form()], name: Annotated[str, Form()] = "") -> Response:
    """A deck from a pasted deck code, Piltover Archive link or list (decks/importing.py)."""
    catalog = load_deck_catalog(st.paths.catalog_db)
    try:
        # links.download is looked up here, at call time, so a test can swap in a fake site.
        imported = read_deck(text, CardMatcher(st.paths.catalog_db), catalog, fetch=links.download)
        legend = next(iter(imported.cards.get("legend", {})), None)
        default = f"{catalog.cards[legend].name} deck"[:decks.NAME_LIMIT] if legend else "Imported deck"
        cards = dict(imported.cards)
        if legend and not cards.get("rune") and not any(p.section == "rune" for p in imported.problems):
            cards["rune"] = split_runes(catalog.cards[legend].domains, basic_runes(st.paths.catalog_db))
        deck_id = decks.create_deck(con, user.id, name.strip() or default, catalog, cards)
        # What couldn't be read stays with the deck; the builder asks the owner to fix it.
        decks.set_problems(con, user.id, deck_id, imported.problems)
    except PipelineError as exc:
        return render_new(request, st, user, error=f"{exc.message} {exc.fix}", text=text, name=name, status_code=400)
    return RedirectResponse(f"/decks/{deck_id}/edit", status_code=303)


# --- One deck ------------------------------------------------------------------------------------


@router.get("/{deck_id}")
def deck_show(request: Request, deck_id: int, st: State, user: SignedIn, con: Database) -> Response:
    deck = decks.get_deck(con, user.id, deck_id)
    dp = deck_view.deck_page(st.paths, st.config.pictures, con, user.id, deck)
    try:
        code, code_error = deck_code(deck.cards, dp.catalog), None
    except PipelineError as exc:  # a card no deck code can hold, or an empty deck
        code, code_error = None, f"{exc.message} {exc.fix}"
    return page(request, "deck.html", user, active="decks", dp=dp, export=export_text(deck.cards, dp.catalog),
                code=code, code_error=code_error, mine=deck.owner_id == user.id)


@router.get("/{deck_id}/export.txt")
def deck_export(deck_id: int, st: State, user: SignedIn, con: Database) -> Response:
    deck = decks.get_deck(con, user.id, deck_id)
    text = export_text(deck.cards, load_deck_catalog(st.paths.catalog_db))
    safe = "".join(ch if ch.isalnum() else "-" for ch in deck.name).strip("-") or "deck"
    return PlainTextResponse(text, headers={"Content-Disposition": f'attachment; filename="{safe}.txt"'})


@router.post("/{deck_id}/details", dependencies=[SameOrigin])
def deck_details(request: Request, deck_id: int, st: State, user: SignedIn, con: Database,
                 name: Annotated[str, Form()], description: Annotated[str, Form()] = "",
                 public: Annotated[str, Form()] = "") -> Response:
    try:
        decks.update_details(con, user.id, deck_id, name, description.strip(), public == "1")
    except (PermissionDenied, NotFound):
        raise
    except PipelineError as exc:
        return render_builder(request, st, user, con, deck_id, error=f"{exc.message} {exc.fix}", status_code=400)
    return RedirectResponse(f"/decks/{deck_id}/edit?saved=1", status_code=303)


@router.post("/{deck_id}/copy", dependencies=[SameOrigin])
def deck_copy(deck_id: int, st: State, user: SignedIn, con: Database) -> Response:
    new_id = decks.copy_deck(con, user.id, deck_id, load_deck_catalog(st.paths.catalog_db))
    return RedirectResponse(f"/decks/{new_id}/edit", status_code=303)


@router.post("/{deck_id}/delete", dependencies=[SameOrigin])
def deck_delete(deck_id: int, user: SignedIn, con: Database) -> Response:
    decks.delete_deck(con, user.id, deck_id)
    return RedirectResponse("/decks?deleted=1", status_code=303)


# --- The builder ---------------------------------------------------------------------------------


def builder_back(back: str) -> str:
    """The builder's search, from its query string. It is parsed and encoded again and only ever
    put after "?", so a crafted value can't send anyone to another page or site."""
    return urlencode(parse_qsl(back))


@dataclass(frozen=True)
class Slider:
    """One two-handled slider of the filter panel, with where its handles stand."""
    stat: str
    lowest: int
    highest: int
    low: int
    high: int


def without_slider_ends(ranges: dict[str, browse.Range]) -> dict[str, browse.Range]:
    """The ranges the sliders really ask for. An untouched slider still sends its two ends, and
    as a filter that would hide every card without the number (runes, battlefields)."""
    asked = {}
    for stat, (lowest, highest) in SLIDERS.items():
        low, high = ranges.get(stat, (None, None))
        low = None if low is None or low <= lowest else min(low, highest)
        high = None if high is None or high >= highest else max(high, lowest)
        if low is not None or high is not None:
            asked[stat] = (low, high)
    return asked


def sliders(filters: browse.CatalogFilters) -> list[Slider]:
    found = []
    for stat, (lowest, highest) in SLIDERS.items():
        low, high = filters.bound(stat, 0), filters.bound(stat, 1)
        found.append(Slider(stat, lowest, highest, lowest if low is None else low, highest if high is None else high))
    return found


def render_builder(request: Request, st: AppState, user: User, con: sqlite3.Connection, deck_id: int,
                   *, error: str | None = None, status_code: int = 200) -> Response:
    deck = decks.get_deck(con, user.id, deck_id)
    if deck.owner_id != user.id:
        return RedirectResponse(f"/decks/{deck_id}", status_code=303)  # someone else's: view and copy only
    paths = st.paths
    dp = deck_view.deck_page(paths, st.config.pictures, con, user.id, deck)
    catalog = dp.catalog
    query = request.query_params
    tab = "battlefields" if query.get("tab") == "battlefields" else "cards"
    card_type = query.get("type", "") if query.get("type", "") in BUILDER_TYPES else ""
    show_all = query.get("all") == "1"  # also cards the Legend's domains don't allow
    sort = query.get("sort", "") if query.get("sort", "") in BUILDER_SORTS else "set"
    panel_keys = ["tag", *(f"{stat}_{end}" for stat in SLIDERS for end in ("min", "max"))]
    filters = browse.CatalogFilters.from_query({key: query.getlist(key) for key in ["q", "domain", *panel_keys]})
    filters = replace(filters, ranges=without_slider_ends(filters.ranges))
    if tab == "battlefields":  # only the search box: always set order, no filters
        card_type, sort, filters = "Battlefield", "set", browse.CatalogFilters(text=filters.text)

    # The search always looks in rules text as well as names (asked for by the user, 2026-12-01).
    found = search(paths.catalog_db, catalog, browse.CatalogFilters(
        text=filters.text, in_text=True, domains=filters.domains, type=card_type,
        tag=filters.tag, ranges=filters.ranges))
    legend = dp.legend.deck_card if dp.legend else None
    identity = frozenset(legend.domains) if legend else frozenset()
    tags = champion_tags(legend, catalog.champion_names) if legend else frozenset()
    if card_type == "":  # "All deck cards": a Legend has its own menu choice, battlefields their tab
        found = [c for c in found if catalog.cards[c.card.id].type in DECK_CARD_TYPES]
    if card_type != "Legend":
        if legend and not show_all:
            found = [c for c in found if fits_domains(catalog.cards[c.card.id], identity)]
    prices = card_prices(paths.prices_db, paths.catalog_db, [c.card.id for c in found]) if sort == "price" else {}
    if sort == "energy":  # cheapest first, then name: how players read a deck
        found.sort(key=lambda c: (c.energy is None, c.energy or 0, c.card.name.casefold()))
    else:
        found = browse.sort_cards(found, sort, prices)
    shown = browse.page_of(found, browse.number(query.get("page", "")) or 1, SEARCH_PAGE_SIZE)

    owned_names = owned_by_name(db.collection(con, user.id, user.id), catalog)  # your own collection
    # The number under a card: copies where a click adds it, and for a unit also the Chosen Champion.
    copies_in = {"main": ("main", "champion"), "battlefield": ("battlefield",), "legend": ("legend",)}
    results = []
    for c in shown.cards:
        deck_card = catalog.cards[c.card.id]
        results.append({
            "card": c.card, "deck_card": deck_card, "picture": st.config.pictures.grid(c.card),
            "owned": owned_names.get(deck_card.name, 0), "section": default_section(deck_card),
            "copies": sum(deck.cards.get(s, {}).get(c.card.id, 0) for s in copies_in[default_section(deck_card)]),
            "fits": not legend or fits_domains(deck_card, identity),
            "can_champion": bool(legend) and deck_card.type == "Unit" and deck_card.supertype == "Champion"
                            and has_tag(deck_card, tags),
            "can_side": deck_card.type in DECK_CARD_TYPES,  # also: a playset makes sense
            "banned": is_banned(deck_card, dp.ban_list.names),
        })
    kept = [(k, v) for k, v in query.multi_items() if k not in ("page", "saved", "fixed")]
    unfiltered = [(k, v) for k, v in kept if k not in panel_keys]  # the Clear link
    return page(request, "deck_edit.html", user, status_code=status_code, active="decks", dp=dp, tab=tab, results=results,
                page_info=shown, total=len(found), filters=filters, card_type=card_type, types=BUILDER_TYPES,
                show_all=show_all, sort=sort, sorts=BUILDER_SORTS, back=urlencode(kept), error=error,
                tags=browse.all_tags(paths.catalog_db), sliders=sliders(filters),
                filter_count=bool(filters.tag) + len(filters.ranges), clear=urlencode(unfiltered),
                saved=query.get("saved") == "1", fixed=browse.number(query.get("fixed", "")),
                import_problems=decks.deck_problems(con, user.id, deck_id))


@router.get("/{deck_id}/edit")
def deck_edit(request: Request, deck_id: int, st: State, user: SignedIn, con: Database) -> Response:
    return render_builder(request, st, user, con, deck_id)


def moves_on(dp: deck_view.DeckPage, main_was_full: bool) -> bool:
    """Did this change fill the main deck, with battlefields still to choose?"""
    battlefields = dp.section("battlefield")
    return dp.main_full and not main_was_full and battlefields is not None and not battlefields.complete


def after_change(request: Request, st: AppState, user: User, con: sqlite3.Connection, deck_id: int,
                 back: str, error: str | None = None, main_was_full: bool = True) -> Response:
    """The builder's script gets the deck panel alone; a plain form post goes back to the builder.

    A change that fills the main deck moves on to the Battlefields tab, unless the deck has its
    battlefields already (asked for by the user, 2026-12-15)."""
    if request.headers.get("x-deck-panel") == "1":
        deck = decks.get_deck(con, user.id, deck_id)
        dp = deck_view.deck_page(st.paths, st.config.pictures, con, user.id, deck)
        return templates.TemplateResponse(request, "deck_panel.html", {"dp": dp, "back": builder_back(back),
                                                                     "move_on": moves_on(dp, main_was_full),
                                                                     "error": error, "user": user},
                                          status_code=400 if error else 200)
    if error:
        return render_builder(request, st, user, con, deck_id, error=error, status_code=400)
    query = builder_back(back)
    if not main_was_full:
        dp = deck_view.deck_page(st.paths, st.config.pictures, con, user.id, decks.get_deck(con, user.id, deck_id))
        if moves_on(dp, main_was_full):
            return RedirectResponse(f"/decks/{deck_id}/edit?tab=battlefields#card-tabs", status_code=303)
    return RedirectResponse(f"/decks/{deck_id}/edit" + (f"?{query}" if query else "") + "#deck-panel", status_code=303)


def move_copy_to_champion(con: sqlite3.Connection, user_id: int, deck_id: int, name: str, catalog: DeckCatalog) -> None:
    """After a card became the Chosen Champion: with 3 copies already in the deck, one of them is
    the champion now, so it leaves the main deck (or sideboard) instead of making a 4th."""
    deck = decks.get_deck(con, user_id, deck_id).cards
    if copies_of(deck, catalog.cards, name, *LIMITED_SECTIONS) <= MAX_COPIES:
        return
    for section in ("main", "sideboard"):
        for card_id in deck.get(section, {}):
            if card_id in catalog.cards and catalog.cards[card_id].name == name:
                decks.change_copies(con, user_id, deck_id, section, card_id, -1, catalog)
                return


@router.post("/{deck_id}/cards", dependencies=[SameOrigin])
def deck_change_card(request: Request, deck_id: int, st: State, user: SignedIn, con: Database,
                     card_id: Annotated[str, Form()], section: Annotated[str, Form()],
                     change: Annotated[str, Form()], back: Annotated[str, Form()] = "") -> Response:
    """A click on a card (add one), + / −, or a choice from a card's menu: "Add a playset"
    (change=playset: up to 3 copies), sideboard, Chosen Champion, Legend, extra Legend."""
    try:
        if change not in CHANGES:
            raise PipelineError("Unknown change.", "Reload the page and try again.")
        catalog = load_deck_catalog(st.paths.catalog_db)
        deck = decks.get_deck(con, user.id, deck_id).cards
        main_was_full = count(deck, "main") >= MAIN_DECK_SIZE - 1  # 39 and the Chosen Champion
        card = catalog.cards.get(card_id)
        delta = -1 if change == "remove" else 1
        if change == "remove" and section == "main" and card_id in deck.get("champion", {}) and card_id not in deck.get("main", {}):
            section = "champion"  # − under a card's picture: its last copy is the Chosen Champion
        if card and change != "remove" and section in ("main", "sideboard"):
            # At most 3 of a name, the Chosen Champion and sideboard included.
            have = copies_of(deck, catalog.cards, card.name, *LIMITED_SECTIONS)
            if have >= MAX_COPIES:
                raise PipelineError(f"You already have {have} copies of {card.name}.",
                                    f"At most {MAX_COPIES} are allowed, with the Chosen Champion and sideboard.")
            if change == "playset":
                delta = MAX_COPIES - have
        decks.change_copies(con, user.id, deck_id, section, card_id, delta, catalog)
        if card and change == "add" and section == "champion":
            move_copy_to_champion(con, user.id, deck_id, card.name, catalog)
        if section == "legend" and delta > 0:
            # A new Legend can bring other domains: runes that no longer fit start again, split evenly.
            runes = decks.get_deck(con, user.id, deck_id).cards.get("rune", {})
            domains = catalog.cards[card_id].domains
            if not runes or any(i in catalog.cards and not fits_domains(catalog.cards[i], frozenset(domains)) for i in runes):
                decks.replace_section(con, user.id, deck_id, "rune", split_runes(domains, basic_runes(st.paths.catalog_db)), catalog)
    except (PermissionDenied, NotFound):
        raise
    except PipelineError as exc:
        return after_change(request, st, user, con, deck_id, back, error=f"{exc.message} {exc.fix}")
    return after_change(request, st, user, con, deck_id, back, main_was_full=main_was_full)


@router.post("/{deck_id}/fix", dependencies=[SameOrigin])
async def deck_fix_lines(request: Request, deck_id: int, st: State, user: SignedIn, con: Database) -> Response:
    """The lines of an import that couldn't be read (decks.deck_problems): read the owner's
    corrected lines again and add the cards that now match; a line still wrong stays, with its
    new reason. An emptied box drops its line; action=drop drops them all."""
    form = await request.form()
    problems = decks.deck_problems(con, user.id, deck_id)  # owner only
    if form.get("action") == "drop":
        decks.set_problems(con, user.id, deck_id, [])
        return RedirectResponse(f"/decks/{deck_id}/edit", status_code=303)
    lines: list[tuple[str | None, str, int]] = []
    for n, problem in enumerate(problems):
        typed = form.get(f"line-{n}", problem.line)
        for text in (typed if isinstance(typed, str) else problem.line).splitlines():
            if text.strip():
                lines.append((problem.section, text.strip(), n + 1))
    catalog = load_deck_catalog(st.paths.catalog_db)
    read = read_lines(lines, CardMatcher(st.paths.catalog_db), catalog)
    try:
        decks.add_cards(con, user.id, deck_id, read.cards, catalog)
    except (PermissionDenied, NotFound):
        raise
    except PipelineError as exc:
        return render_builder(request, st, user, con, deck_id, error=f"{exc.message} {exc.fix}", status_code=400)
    decks.set_problems(con, user.id, deck_id, read.problems)
    return RedirectResponse(f"/decks/{deck_id}/edit?fixed={read.card_count()}", status_code=303)


@router.post("/{deck_id}/runes", dependencies=[SameOrigin])
def deck_match_runes(request: Request, deck_id: int, st: State, user: SignedIn, con: Database,
                     back: Annotated[str, Form()] = "") -> Response:
    """Replace the rune deck with one that follows the deck's power costs (summary.runes_by_power)."""
    catalog = load_deck_catalog(st.paths.catalog_db)
    deck = decks.get_deck(con, user.id, deck_id)
    legend = next((catalog.cards[i] for i in deck.cards.get("legend", {}) if i in catalog.cards), None)
    try:
        if legend is None:
            raise PipelineError("The deck has no Legend, so its rune domains aren't known.", "Choose a Legend first.")
        runes = runes_by_power(deck.cards, catalog, legend.domains, basic_runes(st.paths.catalog_db))
        decks.replace_section(con, user.id, deck_id, "rune", runes, catalog)
    except (PermissionDenied, NotFound):
        raise
    except PipelineError as exc:
        return after_change(request, st, user, con, deck_id, back, error=f"{exc.message} {exc.fix}")
    return after_change(request, st, user, con, deck_id, back)

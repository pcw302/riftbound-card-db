"""Bulk add: paste a list or upload a CSV, check the preview, add the cards (web/importing.py keeps the list)."""

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from starlette.datastructures import UploadFile

from riftbound_card_db.catalog.lookup import all_sets, cards_in_set, search_by_name
from riftbound_card_db.catalog.match import CardMatcher
from riftbound_card_db.catalog.prices import card_prices, finish_for
from riftbound_card_db.collection import bulk, db
from riftbound_card_db.errors import NotFound, PipelineError
from riftbound_card_db.web import importing
from riftbound_card_db.web.deps import Database, SameOrigin, SignedIn, State, page

router = APIRouter()


@router.get("/add")
def add_page(request: Request, st: State, user: SignedIn) -> Response:
    return page(request, "add.html", user, active="scan", sets=all_sets(st.paths.catalog_db))


@router.post("/add", dependencies=[SameOrigin])
async def add_list(request: Request, st: State, user: SignedIn, con: Database) -> Response:
    """Read and match the list, keep it for review, and show the preview (Post/Redirect/Get)."""
    owner = user.id  # your own collection, as with scanning
    db.require(db.can_edit(con, user.id, owner), "change this collection")
    form = await request.form()
    upload = form.get("file")
    # A file chooser left empty still sends a part with no name and no bytes.
    if isinstance(upload, UploadFile) and upload.filename:
        data = await upload.read(bulk.MAX_BYTES + 1)  # one byte more than allowed is enough to refuse it
        source = "csv"
        lines, ignored = bulk.read_csv(data)
    else:
        text = form.get("list")
        source = "text"
        lines, ignored = bulk.read_text(text if isinstance(text, str) else ""), []
    if not lines:
        raise PipelineError(
            "There are no cards in the list.",
            "Paste one card per line, like “3x Jinx - Loose Cannon” or “OGN-202”, or choose a CSV file.",
        )
    # Loading the matcher reads the catalog's names and codes (a few milliseconds), so a
    # fresh one per list is simpler than keeping one in memory and refreshing it after `update`.
    matches = bulk.match_lines(lines, CardMatcher(st.paths.catalog_db))
    pending = importing.start_import(st.paths.pending_imports, user.id, owner, source, matches, ignored)
    return RedirectResponse(f"/imports/{pending.token}", status_code=303)


@router.get("/imports/{token}")
def preview_page(request: Request, token: str, st: State, user: SignedIn, nothing: int | None = None) -> Response:
    paths = st.paths
    pending = importing.load_import(paths.pending_imports, token, user.id)
    chosen = [row.choice for row in pending.rows if row.choice]
    preview = importing.preview(pending, paths.catalog_db, st.config.pictures,
                                card_prices(paths.prices_db, paths.catalog_db, chosen))
    return page(request, "import_review.html", user, active="scan", pending=pending, preview=preview,
                nothing=nothing, EXACT=bulk.EXACT, CHECK=bulk.CHECK, NOT_FOUND=bulk.NOT_FOUND)


@router.post("/imports/{token}", dependencies=[SameOrigin])
async def preview_submit(request: Request, token: str, st: State, user: SignedIn, con: Database) -> Response:
    """One form, like the scan review: a "Search" button per line, and "Add to collection".
    Every line's choices are saved first, so a search never loses them."""
    paths = st.paths
    pending_dir = paths.pending_imports
    pending = importing.load_import(pending_dir, token, user.id)
    form = await request.form()
    for number, row in enumerate(pending.rows, start=1):
        choice = form.get(f"choice-{number}")
        if choice == "skip":
            row.choice = None
        elif isinstance(choice, str) and choice in row.options:
            row.choice = choice
        quantity = form.get(f"quantity-{number}")
        if isinstance(quantity, str) and quantity.strip().isdigit() and 1 <= int(quantity) <= bulk.MAX_COPIES:
            row.quantity = int(quantity)  # anything else keeps the quantity as it was
        finish = form.get(f"finish-{number}")
        if finish in db.FINISHES:
            row.finish = str(finish)
        search = form.get(f"search-{number}")
        if isinstance(search, str):
            row.search = search.strip()
    action = str(form.get("action", ""))

    if action.startswith("search-"):
        number = int(action.removeprefix("search-")) if action.removeprefix("search-").isdigit() else 0
        if not 1 <= number <= len(pending.rows):
            raise importing.pending_imports(pending_dir).not_found()
        row = pending.rows[number - 1]
        found = [info.id for info in search_by_name(paths.catalog_db, row.search)] if row.search else []
        row.options += [card_id for card_id in found if card_id not in row.options]
        if found:
            row.choice = found[0]  # someone who searched wants what they searched for
        importing.save_import(pending_dir, pending)
        query = "" if found or not row.search else f"?nothing={number}"
        return RedirectResponse(f"/imports/{token}{query}#row-{number}", status_code=303)

    # Kept first, so if adding is refused (nothing chosen), going back still shows the choices.
    importing.save_import(pending_dir, pending)
    # The same finish rule as scanning: a card sold only in foil is never saved as normal.
    prices = card_prices(paths.prices_db, paths.catalog_db, [row.choice for row in pending.rows if row.choice])
    for row in pending.rows:
        row.finish = finish_for(prices, row.choice, row.finish)
    copies = importing.copies(pending)
    # Same checks and single transaction as everywhere else (permission, card ids,
    # finishes, quantities); save_import refuses a list with nothing chosen.
    db.save_import(con, user.id, pending.owner_id, copies, pending.source, len(pending.rows), paths.catalog_db)
    importing.finish_import(pending_dir, pending)
    return RedirectResponse(f"/collection?imported={sum(copies.values())}", status_code=303)


# --- Fill in a set ------------------------------------------------------------------------
# Every card of one set with a Normal and a Foil box: the quickest way to enter a binder
# sorted by set. Each box already names one exact card, so there is nothing to match and
# no preview: the counts are added straight away (and can be undone in Settings).


def set_page(request: Request, st: State, user: SignedIn, con: Database, set_id: str,
             values: dict[str, str] | None = None, error: str | None = None, status_code: int = 200) -> Response:
    cards = cards_in_set(st.paths.catalog_db, set_id)
    if not cards:
        raise NotFound(f"There is no set {set_id!r} in the catalog.", "Pick a set on the Add a list page.")
    name = next((s.name for s in all_sets(st.paths.catalog_db) if s.set_id == set_id), set_id)
    return page(request, "add_set.html", user, status_code=status_code, active="scan", set_id=set_id, set_name=name,
                cards=cards, owned=db.collection_finishes(con, user.id, user.id), values=values or {}, error=error,
                finishes=db.FINISHES)


@router.get("/add/set/{set_id}")
def add_set_page(request: Request, set_id: str, st: State, user: SignedIn, con: Database) -> Response:
    return set_page(request, st, user, con, set_id)


@router.post("/add/set/{set_id}", dependencies=[SameOrigin])
async def add_set(request: Request, set_id: str, st: State, user: SignedIn, con: Database) -> Response:
    paths = st.paths
    cards = cards_in_set(paths.catalog_db, set_id)
    if not cards:
        raise NotFound(f"There is no set {set_id!r} in the catalog.", "Pick a set on the Add a list page.")
    form = await request.form()
    # Only this set's boxes are read; anything else in the form is ignored.
    values = {f"{finish}-{card.id}": str(form.get(f"{finish}-{card.id}") or "").strip()
              for card in cards for finish in db.FINISHES}
    counts: dict[tuple[str, str], int] = {}
    for card in cards:
        for finish in db.FINISHES:
            text = values[f"{finish}-{card.id}"]
            if not text:
                continue
            if not text.isdigit() or int(text) > bulk.MAX_COPIES:
                # The page comes back with every box as typed, so one typo doesn't lose a whole set.
                error = f"{card.label()}: “{text}” isn't a number of {finish} copies. Use a whole number from 0 to {bulk.MAX_COPIES}."
                return set_page(request, st, user, con, set_id, values, error, status_code=400)
            if int(text) > 0:
                counts[(card.id, finish)] = int(text)
    if not counts:
        return set_page(request, st, user, con, set_id, values, "No counts were filled in: type how many copies "
                        "you have in a card's Normal or Foil box.", status_code=400)
    # The same finish rule as scanning: a card sold only in foil is never saved as normal.
    prices = card_prices(paths.prices_db, paths.catalog_db, [card_id for card_id, _ in counts])
    copies: dict[tuple[str, str], int] = {}
    for (card_id, finish), count in counts.items():
        key = (card_id, finish_for(prices, card_id, finish))
        copies[key] = copies.get(key, 0) + count
    db.save_import(con, user.id, user.id, copies, "set", len(counts), paths.catalog_db)
    return RedirectResponse(f"/collection?imported={sum(copies.values())}", status_code=303)


# --- Undo (listed on Settings) --------------------------------------------------------------


@router.post("/undo-import/{import_id}", dependencies=[SameOrigin])
def undo(import_id: int, user: SignedIn, con: Database) -> Response:
    removed = db.undo_import(con, user.id, import_id)  # checks it's yours (or shared for editing) and recent
    return RedirectResponse(f"/settings?undone={removed}", status_code=303)

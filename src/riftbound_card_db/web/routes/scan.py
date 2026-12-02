"""Scanning: upload a photo, review what was found, add the chosen cards (web/scanning.py does the work)."""

import json
from pathlib import Path

from fastapi import APIRouter, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from riftbound_card_db.catalog.lookup import search_by_name
from riftbound_card_db.catalog.prices import card_prices, finish_for
from riftbound_card_db.collection import db
from riftbound_card_db.collection.scan import decode_photo, store_photo
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.web import scanning
from riftbound_card_db.web.deps import Database, SameOrigin, SignedIn, State, page
from riftbound_card_db.web.uploads import keep_upload

router = APIRouter()
# Phone photos are 3-8 MB; anything far bigger is not a photo of cards.
MAX_PHOTO_BYTES = 25 * 1024 * 1024


@router.get("/scan")
def scan_page(request: Request, user: SignedIn, con: Database) -> Response:
    quantities = db.collection(con, user.id, user.id)
    return page(request, "scan.html", user, active="scan",
                total=sum(quantities.values()), unique=len(quantities))


# A plain `def`: FastAPI runs it on a worker thread, so a scan taking a few seconds
# doesn't stop other pages from loading meanwhile.
@router.post("/scan", dependencies=[SameOrigin])
def scan_upload(photo: UploadFile, st: State, user: SignedIn, con: Database) -> Response:
    paths = st.paths
    owner = user.id  # your own collection (scanning into a shared one comes with sharing)
    db.require(db.can_edit(con, user.id, owner), "change this collection")  # before the slow part
    if st.scanner is None:
        raise scanning.no_scanner()
    data = photo.file.read(MAX_PHOTO_BYTES + 1)
    if not data:
        raise PipelineError("No photo was uploaded.", "Choose or take a photo, then try again.")
    if len(data) > MAX_PHOTO_BYTES:
        raise PipelineError(f"The photo is over {MAX_PHOTO_BYTES // 2**20} MB.", "Use a normal phone photo (JPG, PNG or HEIC).")
    name = photo.filename or "the photo"
    suffix = Path(name).suffix or ".jpg"
    try:
        cards = st.scanner.scan(decode_photo(data, name))  # raises PipelineError with PHOTO_TIPS if none are found
    except PipelineError as e:
        if st.config.keep_uploads:  # failed photos are the most useful ones to train on
            keep_upload(paths.uploads, user.id, data, suffix, None, e.message)
        raise
    if st.config.keep_uploads:
        keep_upload(paths.uploads, user.id, data, suffix, cards)
    candidate_ids = [candidate.card.id for card in cards for candidate in card.candidates]
    prices = card_prices(paths.prices_db, paths.catalog_db, candidate_ids)
    review = scanning.start_review(paths.pending_scans, user.id, owner, data, suffix, cards, prices)
    # Post/Redirect/Get: refreshing the review page shows it again instead of re-uploading.
    return RedirectResponse(f"/scans/{review.token}", status_code=303)


@router.get("/scans/{token}")
def review_page(request: Request, token: str, st: State, user: SignedIn, nothing: int | None = None) -> Response:
    review = scanning.load_review(st.paths.pending_scans, token, user.id)
    cards = scanning.review_cards(review, st.paths.catalog_db, st.config.pictures)
    return page(request, "review.html", user, active="scan", review=review, cards=cards,
                confident=sum(1 for card in review.cards if card.confident), nothing=nothing)


@router.get("/scans/{token}/card-{number}.jpg")
def review_crop(token: str, number: int, st: State, user: SignedIn) -> Response:
    review = scanning.load_review(st.paths.pending_scans, token, user.id)
    return FileResponse(scanning.crop_path(st.paths.pending_scans, review, number), media_type="image/jpeg")


@router.post("/scans/{token}", dependencies=[SameOrigin])
async def review_submit(request: Request, token: str, st: State, user: SignedIn, con: Database) -> Response:
    """One form, two buttons: "Search" (for one card) or "Add to collection".
    The radio choices are saved first either way, so a search never loses them."""
    paths = st.paths
    pending_dir = paths.pending_scans
    review = scanning.load_review(pending_dir, token, user.id)
    form = await request.form()
    for number, card in enumerate(review.cards, start=1):
        choice = form.get(f"choice-{number}")
        if choice == "skip":
            card.choice = None
        elif isinstance(choice, str) and choice in card.options:
            card.choice = choice
        search = form.get(f"search-{number}")
        card.search = search.strip() if isinstance(search, str) else ""
        finish = form.get(f"finish-{number}")
        if finish in db.FINISHES:
            card.finish = str(finish)
    action = str(form.get("action", ""))

    if action.startswith("search-"):
        number = int(action.removeprefix("search-")) if action.removeprefix("search-").isdigit() else 0
        if not 1 <= number <= len(review.cards):
            raise scanning.pending_scans(pending_dir).not_found()
        card = review.cards[number - 1]
        found = [info.id for info in search_by_name(paths.catalog_db, card.search)] if card.search else []
        card.options += [card_id for card_id in found if card_id not in card.options]
        if found:
            card.choice = found[0]  # someone who searched wants what they searched for
        scanning.save_review(pending_dir, review)
        query = "" if found or not card.search else f"?nothing={number}"
        return RedirectResponse(f"/scans/{token}{query}#card-{number}", status_code=303)

    prices = card_prices(paths.prices_db, paths.catalog_db, [card.choice for card in review.cards if card.choice])
    # The toggle was preset for the best guess, and the user may have chosen another card
    # since: finish_for corrects it if the chosen card is only sold in the other finish.
    records = [
        db.ScanCardRecord(json.dumps(card.corners), card.predicted_id, card.predicted_score, card.choice,
                          finish_for(prices, card.choice, card.finish))
        for card in review.cards
    ]
    # Same checks and single transaction as the command line's scan: the card ids
    # must be in the catalog and the user must be allowed to change the collection.
    db.require(db.can_edit(con, user.id, review.owner_id), "change this collection")
    photo_file = store_photo(scanning.photo_bytes(pending_dir, review), review.photo_suffix, paths.scans)
    db.save_scan(con, user.id, review.owner_id, photo_file, records, paths.catalog_db)
    scanning.finish_review(pending_dir, review)
    added = sum(1 for card in review.cards if card.choice is not None)
    return RedirectResponse(f"/collection?added={added}", status_code=303)

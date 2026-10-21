"""The web app: FastAPI pages rendered on the server with Jinja2 templates.

Start it with `uv run riftbound-card-db web`. Pages follow the mockup in design/
(docs/web-design-plan.md); the stylesheets in static/ are copies of design/tokens.css
and design/app.css.

Who is signed in is kept in a signed session cookie that holds only the user id.
Every page that needs a user asks for `current_user`, so all the pages share one
sign-in check, and collection reads and writes still go through collection/db.py.
"""

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from riftbound_card_db.catalog.lookup import card_details, card_domains, search_by_name
from riftbound_card_db.collection import db
from riftbound_card_db.collection.scan import decode_photo, store_photo
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.web import collection_view as view
from riftbound_card_db.web import scanning
from riftbound_card_db.web.auth import GoogleLogin, LoginFailed, LoginProvider
from riftbound_card_db.web.config import WebConfig

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
SESSION_DAYS = 30
# Phone photos are 3-8 MB; anything far bigger is not a photo of cards.
MAX_PHOTO_BYTES = 25 * 1024 * 1024


@dataclass(frozen=True)
class User:
    id: int
    name: str


class NotSignedIn(Exception):
    """Raised by current_user; turned into a redirect to the sign-in page."""


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """One connection per request, so two requests never share one. Opening it is cheap
    (a file open and a version check)."""
    config: WebConfig = request.app.state.config
    con = db.connect(config.data_dir / "collection.db", any_thread=True)
    try:
        yield con
    finally:
        con.close()


Database = Annotated[sqlite3.Connection, Depends(get_db)]


def current_user(request: Request, con: Database) -> User:
    no_login_user: str | None = request.app.state.config.no_login_user
    if no_login_user is not None:  # test mode (`web --no-login`): skip signing in
        return User(db.user_id(con, no_login_user), no_login_user)
    user_id = request.session.get("user_id")
    name = db.user_name(con, user_id) if isinstance(user_id, int) else None
    if not isinstance(user_id, int) or name is None:  # never signed in, or the user no longer exists
        request.session.clear()
        raise NotSignedIn
    return User(user_id, name)


SignedIn = Annotated[User, Depends(current_user)]


def safe_next(path: str | None) -> str:
    """Where to go after signing in. Only paths on this site are allowed: "//evil.com"
    or "https://evil.com" would send someone off-site straight after they sign in."""
    if path and path.startswith("/") and not path.startswith("//"):
        return path
    return "/"


def page(request: Request, template: str, user: User | None, status_code: int = 200, **context: object) -> Response:
    return templates.TemplateResponse(request, template, {"user": user, **context}, status_code=status_code)


def create_app(config: WebConfig, login: LoginProvider | None = None, scanner: scanning.Scanner | None = None) -> FastAPI:
    """scanner: the loaded recognition models (`cli web` passes them); without one,
    every page works except scanning, which says how to fix it."""
    app = FastAPI(title="Riftdex", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.config = config
    provider = login or GoogleLogin(config)
    app.add_middleware(
        SessionMiddleware,
        secret_key=config.session_secret,
        max_age=SESSION_DAYS * 24 * 60 * 60,
        # "lax": the browser sends the cookie when Google redirects back here (a normal
        # link), but not with forms posted from other sites, which stops them signing you out.
        same_site="lax",
        https_only=config.https,  # over HTTPS, never send the cookie unencrypted
    )
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    # Card pictures downloaded by `update` (data/images/). They are public catalog
    # pictures, not user data, so they need no sign-in. check_dir=False: the app still
    # starts before the first `update`, and tiles then show the card name instead.
    images_dir = config.data_dir / "images"
    app.mount("/images", StaticFiles(directory=images_dir, check_dir=False), name="images")
    catalog_db = config.data_dir / "catalog.db"
    pending_dir = config.data_dir / "pending_scans"

    @app.exception_handler(NotSignedIn)
    async def go_sign_in(request: Request, exc: NotSignedIn) -> Response:
        request.session["next"] = request.url.path
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(scanning.NotFound)
    async def not_found(request: Request, exc: scanning.NotFound) -> Response:
        return page(request, "error.html", None, status_code=404, message="There is no scan to review at this address.",
                    fix="It was already added, or it is more than a day old. Scan the photo again.")

    @app.exception_handler(PipelineError)
    async def show_error(request: Request, exc: PipelineError) -> Response:
        return page(request, "error.html", None, status_code=400, message=exc.message, fix=exc.fix)

    @app.get("/")
    def home(user: SignedIn) -> Response:
        return RedirectResponse("/collection", status_code=303)

    # --- Signing in and out -------------------------------------------------------

    @app.get("/login")
    def login_page(request: Request) -> Response:
        if "user_id" in request.session or config.no_login_user is not None:
            return RedirectResponse("/", status_code=303)
        return page(request, "login.html", None)

    @app.get("/login/google")
    async def login_google(request: Request) -> Response:
        return await provider.start(request, f"{config.public_url}/auth/google")

    @app.get("/auth/google")
    async def auth_google(request: Request, con: Database) -> Response:
        try:
            account = await provider.finish(request)
        except LoginFailed as e:
            return page(request, "login.html", None, status_code=400, error=str(e))
        user_id = db.user_for_google_account(con, account.subject, account.email, account.email_verified)
        next_path = safe_next(request.session.get("next"))
        # A fresh session on every sign-in, so a cookie set before signing in can't be
        # reused afterwards ("session fixation").
        request.session.clear()
        request.session["user_id"] = user_id
        return RedirectResponse(next_path, status_code=303)

    @app.post("/logout")
    def logout(request: Request) -> Response:
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # --- Pages (filled in by steps 2-4 of docs/web-design-plan.md) --------------------

    @app.get("/scan")
    def scan_page(request: Request, user: SignedIn, con: Database) -> Response:
        quantities = db.collection(con, user.id, user.id)
        return page(request, "scan.html", user, active="scan",
                    total=sum(quantities.values()), unique=len(quantities))

    # A plain `def`: FastAPI runs it on a worker thread, so a scan taking a few seconds
    # doesn't stop other pages from loading meanwhile.
    @app.post("/scan")
    def scan_upload(photo: UploadFile, user: SignedIn, con: Database) -> Response:
        owner = user.id  # your own collection (scanning into a shared one comes with sharing)
        db.require(db.can_edit(con, user.id, owner), "change this collection")  # before the slow part
        if scanner is None:
            raise scanning.no_scanner()
        data = photo.file.read(MAX_PHOTO_BYTES + 1)
        if not data:
            raise PipelineError("No photo was uploaded.", "Choose or take a photo, then try again.")
        if len(data) > MAX_PHOTO_BYTES:
            raise PipelineError(f"The photo is over {MAX_PHOTO_BYTES // 2**20} MB.", "Use a normal phone photo (JPG, PNG or HEIC).")
        name = photo.filename or "the photo"
        cards = scanner.scan(decode_photo(data, name))  # raises PipelineError with PHOTO_TIPS if none are found
        review = scanning.start_review(pending_dir, user.id, owner, data, Path(name).suffix or ".jpg", cards)
        # Post/Redirect/Get: refreshing the review page shows it again instead of re-uploading.
        return RedirectResponse(f"/scans/{review.token}", status_code=303)

    @app.get("/scans/{token}")
    def review_page(request: Request, token: str, user: SignedIn, nothing: int | None = None) -> Response:
        review = scanning.load_review(pending_dir, token, user.id)
        cards = scanning.review_cards(review, catalog_db, images_dir)
        return page(request, "review.html", user, active="scan", review=review, cards=cards,
                    confident=sum(1 for card in review.cards if card.confident), nothing=nothing)

    @app.get("/scans/{token}/card-{number}.jpg")
    def review_crop(token: str, number: int, user: SignedIn) -> Response:
        review = scanning.load_review(pending_dir, token, user.id)
        return FileResponse(scanning.crop_path(pending_dir, review, number), media_type="image/jpeg")

    @app.post("/scans/{token}")
    async def review_submit(request: Request, token: str, user: SignedIn, con: Database) -> Response:
        """One form, two buttons: "Search" (for one card) or "Add to collection".
        The radio choices are saved first either way, so a search never loses them."""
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
        action = str(form.get("action", ""))

        if action.startswith("search-"):
            number = int(action.removeprefix("search-")) if action.removeprefix("search-").isdigit() else 0
            if not 1 <= number <= len(review.cards):
                raise scanning.NotFound
            card = review.cards[number - 1]
            found = [info.id for info in search_by_name(catalog_db, card.search)] if card.search else []
            card.options += [card_id for card_id in found if card_id not in card.options]
            if found:
                card.choice = found[0]  # someone who searched wants what they searched for
            scanning.save_review(pending_dir, review)
            query = "" if found or not card.search else f"?nothing={number}"
            return RedirectResponse(f"/scans/{token}{query}#card-{number}", status_code=303)

        records = [
            db.ScanCardRecord(json.dumps(card.corners), card.predicted_id, card.predicted_score, card.choice)
            for card in review.cards
        ]
        # Same checks and single transaction as the command line's scan: the card ids
        # must be in the catalog and the user must be allowed to change the collection.
        db.require(db.can_edit(con, user.id, review.owner_id), "change this collection")
        photo_file = store_photo(scanning.photo_bytes(pending_dir, review), review.photo_suffix, config.data_dir / "scans")
        db.save_scan(con, user.id, review.owner_id, photo_file, records, catalog_db)
        scanning.finish_review(pending_dir, review)
        added = sum(1 for card in review.cards if card.choice is not None)
        return RedirectResponse(f"/collection?added={added}", status_code=303)

    @app.get("/collection")
    def collection(
        request: Request,
        user: SignedIn,
        con: Database,
        q: str | None = None,
        # A list, because each ticked chip adds its own `domain=` to the address.
        domain: Annotated[list[str], Query()] = [],
        type: str | None = None,
        sort: str | None = None,
        added: int | None = None,  # set by the review page after a scan is saved
    ) -> Response:
        quantities = db.collection(con, user.id, user.id)
        ids = list(quantities)
        details = card_details(catalog_db, ids)
        tiles = view.make_tiles(quantities, details, card_domains(catalog_db, ids), images_dir)
        filters = view.Filters.from_query(q, domain, type, sort)
        shown = view.filter_tiles(tiles, filters)
        return page(
            request, "collection.html", user, active="collection", title="My collection",
            tiles=shown, filters=filters, total_unique=len(tiles),
            shown_copies=sum(t.quantity for t in shown), missing=view.missing_ids(quantities, details),
            domains=view.DOMAINS, types=view.TYPES, sorts=view.SORTS, added=added,
        )

    @app.get("/shared")
    def shared(request: Request, user: SignedIn) -> Response:
        return page(request, "coming_soon.html", user, active="shared", title="Shared with me")

    @app.get("/settings")
    def settings(request: Request, user: SignedIn) -> Response:
        return page(request, "settings.html", user, active="settings", no_login=config.no_login_user is not None)

    return app

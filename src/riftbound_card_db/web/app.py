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
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from riftbound_card_db.catalog.lookup import card_details, card_domains, search_by_name
from riftbound_card_db.catalog.prices import card_prices, collection_value, price_info
from riftbound_card_db.collection import db
from riftbound_card_db.collection.scan import decode_photo, store_photo
from riftbound_card_db.errors import PermissionDenied, PipelineError
from riftbound_card_db.web import collection_view as view
from riftbound_card_db.web import scanning
from riftbound_card_db.web.scanning import NotFound
from riftbound_card_db.web.auth import GoogleLogin, LoginFailed, LoginProvider
from riftbound_card_db.web.config import WebConfig

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
AVATAR_COLOURS = ["var(--calm)", "var(--order)", "var(--mind)", "var(--body)", "var(--chaos)", "var(--fury)"]


def avatar_colour(name: str) -> str:
    """The same colour for a name every time (crc32 doesn't change between runs, unlike hash())."""
    return AVATAR_COLOURS[zlib.crc32(name.encode()) % len(AVATAR_COLOURS)]


def money(amount: float | None) -> str:
    """'$1,234.56' (TCGplayer prices are US dollars), or 'no price'."""
    return "no price" if amount is None else f"${amount:,.2f}"


templates.env.globals["avatar_colour"] = avatar_colour
templates.env.filters["money"] = money
SESSION_DAYS = 30
SHARE_FIX = "Ask the owner to share their collection with you (they do it in Settings → Sharing)."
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


def find_signed_in_user(request: Request, con: sqlite3.Connection) -> User | None:
    """Who is using the app, or None if nobody is signed in."""
    no_login_user: str | None = request.app.state.config.no_login_user
    if no_login_user is not None:  # test mode (`web --no-login`): skip signing in
        # Settings can switch to another user, to try sharing between users.
        name = request.session.get("test_user")
        if not isinstance(name, str) or db.find_user_id(con, name) is None:
            name = no_login_user
        return User(db.user_id(con, name), name)
    user_id = request.session.get("user_id")
    name = db.user_name(con, user_id) if isinstance(user_id, int) else None
    if not isinstance(user_id, int) or name is None:  # never signed in, or the user no longer exists
        return None
    return User(user_id, name)


def current_user(request: Request, con: Database) -> User:
    user = find_signed_in_user(request, con)
    if user is None:
        request.session.clear()  # drops a cookie for a user that no longer exists
        raise NotSignedIn
    return user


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
    prices_db = config.data_dir / "prices.db"

    @app.exception_handler(NotSignedIn)
    async def go_sign_in(request: Request, exc: NotSignedIn) -> Response:
        request.session["next"] = request.url.path
        return RedirectResponse("/login", status_code=303)

    # --- Error pages: every failure is a page with a suggested fix, never raw JSON -----

    def error_page(request: Request, status_code: int, message: str, fix: str) -> Response:
        # Show the navigation if someone is signed in, so they can carry on from here.
        user = None
        try:
            con = db.connect(config.data_dir / "collection.db", any_thread=True)
            try:
                user = find_signed_in_user(request, con)
            finally:
                con.close()
        except Exception:  # an error page must never fail itself (e.g. the database is the problem)
            pass
        return page(request, "error.html", user, status_code=status_code, message=message, fix=fix)

    @app.exception_handler(PermissionDenied)
    async def forbidden(request: Request, exc: PermissionDenied) -> Response:
        return error_page(request, 403, exc.message, exc.fix)

    @app.exception_handler(NotFound)
    async def not_found(request: Request, exc: NotFound) -> Response:
        return error_page(request, 404, exc.message, exc.fix)

    @app.exception_handler(PipelineError)
    async def show_error(request: Request, exc: PipelineError) -> Response:
        return error_page(request, 400, exc.message, exc.fix)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if exc.status_code == 404:
            return error_page(request, 404, "There is no page at this address.", "Use the menu to get back to the app.")
        if exc.status_code == 405:
            return error_page(request, 405, "This address can't be used that way.",
                              "Go back and use the page's own buttons and links.")
        return error_page(request, exc.status_code, str(exc.detail), "Go back and try again.")

    @app.exception_handler(RequestValidationError)
    async def bad_form(request: Request, exc: RequestValidationError) -> Response:
        # Only from hand-made requests: the app's own forms always send these fields.
        fields = sorted({str(error["loc"][-1]) for error in exc.errors()})
        return error_page(request, 400, f"The form was missing or had a wrong value for: {', '.join(fields)}.",
                          "Go back to the page and send the form again.")

    @app.exception_handler(Exception)
    async def crashed(request: Request, exc: Exception) -> Response:
        # Uvicorn still prints the full traceback in the terminal for debugging.
        return error_page(request, 500, "Something went wrong in the app.",
                          "Try again. If it keeps happening, the terminal running `web` shows what failed.")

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
        candidate_ids = [candidate.card.id for card in cards for candidate in card.candidates]
        prices = card_prices(prices_db, catalog_db, candidate_ids)
        review = scanning.start_review(pending_dir, user.id, owner, data, Path(name).suffix or ".jpg", cards, prices)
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
            finish = form.get(f"finish-{number}")
            if finish in db.FINISHES:
                card.finish = str(finish)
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

        prices = card_prices(prices_db, catalog_db, [card.choice for card in review.cards if card.choice])
        records = [
            db.ScanCardRecord(json.dumps(card.corners), card.predicted_id, card.predicted_score, card.choice,
                              scanning.saved_finish(card, prices))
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

    def owner_access(con: sqlite3.Connection, user: User, owner_name: str) -> tuple[int, str]:
        """(owner id, 'view' or 'edit') for someone's collection, or PermissionDenied (403) / NotFound (404)."""
        owner = db.find_user_id(con, owner_name)
        if owner is None:
            raise NotFound(f"There is no user called {owner_name!r}.", "Check the name in the address.")
        level = db.permission(con, user.id, owner)
        if level is None:
            # The same answer whether or not the collection has cards: nothing about it leaks.
            raise PermissionDenied(f"{owner_name} hasn't shared their collection with you.", SHARE_FIX)
        return owner, level

    def collection_page(request: Request, user: User, con: sqlite3.Connection, owner: int, owner_name: str,
                        level: str, filters: view.Filters, added: int | None) -> Response:
        """My collection and someone else's share one page; `level` decides the edit controls."""
        finishes = db.collection_finishes(con, user.id, owner)
        quantities = {card_id: sum(by_finish.values()) for card_id, by_finish in finishes.items()}
        ids = list(quantities)
        details = card_details(catalog_db, ids)
        prices = card_prices(prices_db, catalog_db, ids)
        tiles = view.make_tiles(quantities, details, card_domains(catalog_db, ids), images_dir, finishes, prices)
        shown = view.filter_tiles(tiles, filters)
        prices_from = price_info(prices_db)
        value = collection_value(finishes, prices) if prices_from else None
        # With filters on, also what the cards shown are worth.
        shown_value = collection_value({t.card.id: finishes[t.card.id] for t in shown}, prices) if value and filters.active else None
        mine = owner == user.id
        return page(
            request, "collection.html", user, active="collection" if mine else "shared",
            title="My collection" if mine else f"{owner_name}'s collection", mine=mine, owner_name=owner_name,
            level=level, tiles=shown, filters=filters, total_unique=len(tiles),
            shown_copies=sum(t.quantity for t in shown), missing=view.missing_ids(quantities, details),
            domains=view.DOMAINS, types=view.TYPES, sorts=view.SORTS, added=added,
            value=value, shown_value=shown_value, prices_from=prices_from,
        )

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
        filters = view.Filters.from_query(q, domain, type, sort)
        return collection_page(request, user, con, user.id, user.name, "edit", filters, added)

    @app.get("/u/{owner_name}")
    def someones_collection(
        request: Request,
        owner_name: str,
        user: SignedIn,
        con: Database,
        q: str | None = None,
        domain: Annotated[list[str], Query()] = [],
        type: str | None = None,
        sort: str | None = None,
    ) -> Response:
        if owner_name == user.name:
            query = f"?{request.url.query}" if request.url.query else ""
            return RedirectResponse(f"/collection{query}", status_code=303)
        owner, level = owner_access(con, user, owner_name)
        filters = view.Filters.from_query(q, domain, type, sort)
        return collection_page(request, user, con, owner, owner_name, level, filters, None)

    # --- One card, with the copies stepper ----------------------------------------------

    @app.get("/u/{owner_name}/cards/{card_id}")
    def card_page(request: Request, owner_name: str, card_id: str, user: SignedIn, con: Database) -> Response:
        owner, level = owner_access(con, user, owner_name)
        card = card_details(catalog_db, [card_id]).get(card_id)
        if card is None:
            raise NotFound(f"There is no card {card_id!r} in the catalog.", "Open the card from a collection page.")
        owned = db.collection_finishes(con, user.id, owner).get(card_id, {})
        tile = view.make_tiles({card_id: sum(owned.values())}, {card_id: card},
                               card_domains(catalog_db, [card_id]), images_dir)[0]
        price = card_prices(prices_db, catalog_db, [card_id]).get(card_id)
        # One copies stepper per finish the card is sold in, plus any finish already owned
        # (copies saved before finishes existed are 'normal', even for foil-only cards).
        sold = list(price.finishes) if price else list(db.FINISHES)
        finishes = [f for f in db.FINISHES if f in sold or f in owned]
        mine = owner == user.id
        return page(request, "card.html", user, active="collection" if mine else "shared", tile=tile,
                    owner_name=owner_name, mine=mine, can_edit=level == "edit", owned=owned, finishes=finishes,
                    price=price, prices_from=price_info(prices_db),
                    back="/collection" if mine else f"/u/{owner_name}")

    @app.post("/u/{owner_name}/cards/{card_id}")
    def change_copies(owner_name: str, card_id: str, user: SignedIn, con: Database,
                      change: Annotated[str, Form()], finish: Annotated[str, Form()] = "normal") -> Response:
        owner, level = owner_access(con, user, owner_name)
        if level != "edit":
            raise PermissionDenied(f"{owner_name} has shared their collection with you to view, not to change.", SHARE_FIX)
        if change == "add":
            db.add_cards(con, user.id, owner, [card_id], catalog_db, finish)  # checks the id and finish
        elif change == "remove":
            db.remove_card(con, user.id, owner, card_id, finish=finish)
        # Back to the card even at 0 copies, so a mistaken "−" can be undone with "+".
        return RedirectResponse(f"/u/{owner_name}/cards/{card_id}", status_code=303)

    # --- Sharing ----------------------------------------------------------------------

    @app.get("/shared")
    def shared(request: Request, user: SignedIn, con: Database) -> Response:
        rows = []
        for share in db.shared_with(con, user.id):
            quantities = db.collection(con, user.id, share.user_id)
            rows.append((share, sum(quantities.values()), len(quantities)))
        return page(request, "shared.html", user, active="shared", rows=rows)

    def settings_page(request: Request, user: User, con: sqlite3.Connection, error: str | None = None,
                      status_code: int = 200) -> Response:
        test_mode = config.no_login_user is not None
        return page(request, "settings.html", user, status_code=status_code, active="settings",
                    no_login=test_mode, shares=db.shares_of(con, user.id), error=error,
                    # Only in test mode: who to switch to. A real app never lists every user.
                    test_users=db.user_names(con) if test_mode else [])

    @app.get("/settings")
    def settings(request: Request, user: SignedIn, con: Database) -> Response:
        return settings_page(request, user, con)

    @app.post("/share")
    def share(request: Request, user: SignedIn, con: Database, viewer: Annotated[str, Form()],
              level: Annotated[str, Form()] = "view", remove: Annotated[str, Form()] = "") -> Response:
        """Share my collection with `viewer` ('view' or 'edit'), or stop sharing (`remove`)."""
        viewer = viewer.strip()
        try:
            viewer_id = db.user_id(con, viewer)
            if remove:
                db.unshare(con, user.id, viewer_id)
            else:
                db.share(con, user.id, viewer_id, level)
        except PipelineError as e:
            # Shown on the settings page itself, so the form is right there to try again.
            return settings_page(request, user, con, error=f"{e.message} {e.fix}", status_code=400)
        return RedirectResponse("/settings", status_code=303)

    @app.post("/test-user")
    def switch_test_user(request: Request, user: SignedIn, con: Database, name: Annotated[str, Form()]) -> Response:
        """Test mode only: act as another existing user, to try sharing on one computer."""
        if config.no_login_user is None:
            raise NotFound("Switching user only exists in test mode.", "Start the app with `web --no-login`.")
        db.user_id(con, name)  # an unknown name is refused with a suggested fix
        request.session["test_user"] = name
        return RedirectResponse("/settings", status_code=303)

    return app

"""The web app: FastAPI pages rendered on the server with Jinja2 templates.

Start it with `uv run riftbound-card-db web`. Pages follow the mockup in design/
(docs/web-design-plan.md); the stylesheets in static/ are copies of design/tokens.css
and design/app.css.

Who is signed in is kept in a signed session cookie that holds only the user id.
Every page that needs a user asks for `current_user`, so all the pages share one
sign-in check, and collection reads and writes still go through collection/db.py.
"""

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from riftbound_card_db.catalog.lookup import card_details, card_domains
from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.web import collection_view as view
from riftbound_card_db.web.auth import GoogleLogin, LoginFailed, LoginProvider
from riftbound_card_db.web.config import WebConfig

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE / "templates")
SESSION_DAYS = 30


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


def create_app(config: WebConfig, login: LoginProvider | None = None) -> FastAPI:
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

    @app.exception_handler(NotSignedIn)
    async def go_sign_in(request: Request, exc: NotSignedIn) -> Response:
        request.session["next"] = request.url.path
        return RedirectResponse("/login", status_code=303)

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
    def scan(request: Request, user: SignedIn) -> Response:
        return page(request, "coming_soon.html", user, active="scan", title="Scan cards")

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
            domains=view.DOMAINS, types=view.TYPES, sorts=view.SORTS,
        )

    @app.get("/shared")
    def shared(request: Request, user: SignedIn) -> Response:
        return page(request, "coming_soon.html", user, active="shared", title="Shared with me")

    @app.get("/settings")
    def settings(request: Request, user: SignedIn) -> Response:
        return page(request, "settings.html", user, active="settings", no_login=config.no_login_user is not None)

    return app

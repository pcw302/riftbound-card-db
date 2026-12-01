"""What every page needs: the app's settings, a database connection, who is signed in,
whose collection it is, and the templates.

FastAPI "dependencies" are functions a route lists as parameters (`user: SignedIn`);
FastAPI calls them for each request. Keeping them here lets the routers in routes/
share one sign-in check and one permission check.
"""

import sqlite3
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Query, Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates

from riftbound_card_db.collection import db
from riftbound_card_db.errors import NotFound, PermissionDenied
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.web import collection_view as view
from riftbound_card_db.web.auth import LoginProvider
from riftbound_card_db.web.config import WebConfig
from riftbound_card_db.web.scanning import Scanner

SHARE_FIX = "Ask the owner to share their collection with you (they do it in Settings → Sharing)."


# --- The app's settings ---------------------------------------------------------------------


@dataclass(frozen=True)
class AppState:
    """Everything create_app() was given, in one typed object (stored on app.state)."""

    config: WebConfig
    paths: DataPaths
    login: LoginProvider
    scanner: Scanner | None  # the loaded recognition models; None = scanning unavailable
    # When this app was made, i.e. when the scanner loaded the catalog and index: an `update`
    # that finished later isn't known to scanning until a restart (the admin page says so).
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))


def app_state(request: Request) -> AppState:
    """The AppState of the app handling this request. Reading `request.app.state.x`
    directly would give mypy an untyped value; this checks it once and returns it typed."""
    state = request.app.state.riftdex
    assert isinstance(state, AppState)
    return state


State = Annotated[AppState, Depends(app_state)]


# --- The database and who is signed in -----------------------------------------------------------


def get_db(request: Request) -> Iterator[sqlite3.Connection]:
    """One connection per request, so two requests never share one. Opening it is cheap
    (a file open and a version check)."""
    con = db.connect(app_state(request).paths.collection_db, any_thread=True)
    try:
        yield con
    finally:
        con.close()


Database = Annotated[sqlite3.Connection, Depends(get_db)]


@dataclass(frozen=True)
class User:
    id: int
    name: str
    is_admin: bool = False  # shows the Admin entry in the navigation; /admin checks it again


class NotSignedIn(Exception):
    """Raised by current_user; turned into a redirect to the sign-in page."""


# Test mode (`web --no-login`) only serves this computer. `cli web` already refuses any
# --host but localhost, but a tunnel (Tailscale Funnel, Cloudflare) connects *from*
# localhost, so the whole internet would be the test user (an admin). Each request is
# checked too: its address must be this computer, and it must not carry the headers a
# tunnel or proxy adds. Checking the address also stops "DNS rebinding" (a web page
# pointing its own domain name at 127.0.0.1).
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "tailscale-funnel-request", "cf-connecting-ip")
TUNNEL_FIX = ("Turn the tunnel off (`tailscale funnel --https=443 off`), or set up Google sign-in "
              "(docs/google-login.md) and start the app without --no-login.")


def check_local_request(request: Request) -> None:
    """Refuse a test-mode request that didn't come straight from this computer."""
    proxied = any(header in request.headers for header in PROXY_HEADERS)
    if proxied or request.url.hostname not in LOCAL_HOSTS:
        raise PermissionDenied("Test mode (--no-login) only works on this computer, without sign-in "
                               "anyone else would be the test user.", TUNNEL_FIX)


def find_signed_in_user(request: Request, con: sqlite3.Connection) -> User | None:
    """Who is using the app, or None if nobody is signed in."""
    no_login_user = app_state(request).config.no_login_user
    if no_login_user is not None:  # test mode (`web --no-login`): skip signing in
        check_local_request(request)
        # Settings can switch to another user, to try sharing between users.
        name = request.session.get("test_user")
        if not isinstance(name, str) or db.find_user_id(con, name) is None:
            name = no_login_user
        uid = db.user_id(con, name)
        return User(uid, name, db.is_admin(con, uid))
    user_id = request.session.get("user_id")
    name = db.user_name(con, user_id) if isinstance(user_id, int) else None
    if not isinstance(user_id, int) or name is None:  # never signed in, or the user no longer exists
        return None
    return User(user_id, name, db.is_admin(con, user_id))


def current_user(request: Request, con: Database) -> User:
    user = find_signed_in_user(request, con)
    if user is None:
        request.session.clear()  # drops a cookie for a user that no longer exists
        raise NotSignedIn
    return user


SignedIn = Annotated[User, Depends(current_user)]


def current_admin(user: SignedIn) -> User:
    """The signed-in user, who must be an admin. Everyone else gets the same 404 as for an
    address that doesn't exist, so the page's existence isn't revealed."""
    if not user.is_admin:
        raise NotFound("There is no page here.", "Check the address.")
    return user


AdminUser = Annotated[User, Depends(current_admin)]


CROSS_SITE_FIX = "Open the admin page of this app yourself and use its buttons there."


def same_origin(request: Request, st: State) -> None:
    """Refuse a state-changing request that another site's page made the browser send (CSRF).

    Needed because in test mode (`web --no-login`) nobody signs in: the browser is "signed in"
    without any cookie, so SameSite cookies protect nothing, and the test user may be an admin.
    Browsers say where a request came from: `Sec-Fetch-Site` (cross-site for another site) and
    `Origin` (the sending page's scheme://host[:port]). A request with neither (curl, scripts,
    tests) passes: it isn't a browser being tricked. The app's own origin is this request's
    address, or PUBLIC_URL's (behind an HTTPS tunnel the app itself sees plain http)."""
    if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        raise PermissionDenied("This request was sent from another site.", CROSS_SITE_FIX)
    origin = request.headers.get("origin")
    if origin is None:
        return
    public = urlsplit(st.config.public_url)
    allowed = {f"{request.url.scheme}://{request.url.netloc}".lower(), f"{public.scheme}://{public.netloc}".lower()}
    if origin.lower() not in allowed:  # includes "null" (a sandboxed or privacy-hidden sender)
        raise PermissionDenied("This request was sent from another site.", CROSS_SITE_FIX)


SameOrigin = Depends(same_origin)  # for a route's `dependencies=[SameOrigin]`: it runs first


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


def collection_filters(
    q: str | None = None,
    # A list, because each ticked chip adds its own `domain=` to the address.
    domain: Annotated[list[str], Query()] = [],
    type: str | None = None,
    sort: str | None = None,
) -> view.Filters:
    """The collection page's filters, from the address's query string."""
    return view.Filters.from_query(q, domain, type, sort)


CollectionFilters = Annotated[view.Filters, Depends(collection_filters)]


# --- Templates ----------------------------------------------------------------------------------

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
AVATAR_COLOURS = ["var(--calm)", "var(--order)", "var(--mind)", "var(--body)", "var(--chaos)", "var(--fury)"]


def avatar_colour(name: str) -> str:
    """The same colour for a name every time (crc32 doesn't change between runs, unlike hash())."""
    return AVATAR_COLOURS[zlib.crc32(name.encode()) % len(AVATAR_COLOURS)]


def money(amount: float | None) -> str:
    """'$1,234.56' (TCGplayer prices are US dollars), or 'no price'."""
    return "no price" if amount is None else f"${amount:,.2f}"


STATIC_DIR = Path(__file__).parent / "static"


def static_url(path: str) -> str:
    """/static/<path>?v=<when the file last changed>. A changed stylesheet gets a new address, so
    a browser can't keep using its old copy after an update. (2026-12-01: /static is sent without
    cache headers, so browsers reused an old web.css without the builder's card-menu styles and
    the right-click menu closed as soon as it opened.)"""
    try:
        version = (STATIC_DIR / path).stat().st_mtime_ns
    except OSError:
        version = 0  # a missing file 404s as before
    return f"/static/{path}?v={version}"


templates.env.globals["avatar_colour"] = avatar_colour
templates.env.globals["static_url"] = static_url
templates.env.filters["money"] = money


def page(request: Request, template: str, user: User | None, status_code: int = 200, **context: object) -> Response:
    return templates.TemplateResponse(request, template, {"user": user, **context}, status_code=status_code)

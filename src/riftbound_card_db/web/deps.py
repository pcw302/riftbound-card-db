"""What every page needs: the app's settings, a database connection, who is signed in,
whose collection it is, and the templates.

FastAPI "dependencies" are functions a route lists as parameters (`user: SignedIn`);
FastAPI calls them for each request. Keeping them here lets the routers in routes/
share one sign-in check and one permission check.
"""

import sqlite3
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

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


def find_signed_in_user(request: Request, con: sqlite3.Connection) -> User | None:
    """Who is using the app, or None if nobody is signed in."""
    no_login_user = app_state(request).config.no_login_user
    if no_login_user is not None:  # test mode (`web --no-login`): skip signing in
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


templates.env.globals["avatar_colour"] = avatar_colour
templates.env.filters["money"] = money


def page(request: Request, template: str, user: User | None, status_code: int = 200, **context: object) -> Response:
    return templates.TemplateResponse(request, template, {"user": user, **context}, status_code=status_code)

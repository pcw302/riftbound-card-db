"""Collections shared with me, Settings (who I share with, recent imports, my name), and test mode's user switch."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from riftbound_card_db.collection import db, names
from riftbound_card_db.errors import NotFound, PipelineError
from riftbound_card_db.web.config import WebConfig
from riftbound_card_db.web.deps import Database, SameOrigin, SignedIn, State, User, page

router = APIRouter()


@router.get("/shared")
def shared(request: Request, user: SignedIn, con: Database) -> Response:
    rows = []
    # Called through the module (db.shared_with), so a test can swap it for a broken one.
    for share in db.shared_with(con, user.id):
        quantities = db.collection(con, user.id, share.user_id)
        rows.append((share, sum(quantities.values()), len(quantities)))
    return page(request, "shared.html", user, active="shared", rows=rows)


def settings_page(request: Request, config: WebConfig, user: User, con: sqlite3.Connection,
                  error: str | None = None, status_code: int = 200, undone: int | None = None,
                  name_error: str | None = None, renamed: bool = False, name_typed: str | None = None) -> Response:
    test_mode = config.no_login_user is not None
    return page(request, "settings.html", user, status_code=status_code, active="settings",
                no_login=test_mode, shares=db.shares_of(con, user.id), error=error,
                imports=db.recent_imports(con, user.id, user.id), undone=undone,
                name_error=name_error, renamed=renamed, name_rules=names.RULES, name_typed=name_typed,
                # Only in test mode: who to switch to. A real app never lists every user.
                test_users=db.user_names(con) if test_mode else [])


@router.get("/settings")
def settings(request: Request, st: State, user: SignedIn, con: Database, undone: int | None = None,
             renamed: int = 0) -> Response:
    """undone: set after undoing an import, the number of copies it removed. renamed: 1 after a name change."""
    return settings_page(request, st.config, user, con, undone=undone, renamed=renamed == 1)


@router.post("/settings/name", dependencies=[SameOrigin])
def change_name(request: Request, st: State, user: SignedIn, con: Database, name: Annotated[str, Form()]) -> Response:
    """Choose your own user name instead of the one made from your email (names.py has the rules)."""
    if st.config.no_login_user is not None:
        # Test mode finds its user by name (--user, Switch user), so a rename would lose it.
        raise NotFound("Changing your name isn't available in test mode.", "Sign in with Google to change your name.")
    try:
        db.rename_user(con, user.id, name)
    except PipelineError as e:
        # Shown next to the form, so it can be fixed and sent again.
        return settings_page(request, st.config, user, con, name_error=f"{e.message} {e.fix}", status_code=400,
                             name_typed=name)  # kept in the box, so it can be fixed rather than retyped
    return RedirectResponse("/settings?renamed=1#name", status_code=303)


@router.post("/share", dependencies=[SameOrigin])
def share(request: Request, st: State, user: SignedIn, con: Database, viewer: Annotated[str, Form()],
          level: Annotated[str, Form()] = "view", remove: Annotated[str, Form()] = "") -> Response:
    """Share my collection with `viewer` ('view' or 'edit'), or stop sharing (`remove`)."""
    viewer = viewer.strip()
    try:
        viewer_id = db.find_user_id(con, viewer)
        if viewer_id is None:  # not db.user_id: its fix is a CLI command, meant for the app's operator
            raise PipelineError("User not found.", "Check the spelling of their player name (shown in their Settings).")
        if remove:
            db.unshare(con, user.id, viewer_id)
        else:
            db.share(con, user.id, viewer_id, level)
    except PipelineError as e:
        # Shown on the settings page itself, so the form is right there to try again.
        return settings_page(request, st.config, user, con, error=f"{e.message} {e.fix}", status_code=400)
    return RedirectResponse("/settings", status_code=303)


@router.post("/test-user", dependencies=[SameOrigin])
def switch_test_user(request: Request, st: State, user: SignedIn, con: Database,
                     name: Annotated[str, Form()]) -> Response:
    """Test mode only: act as another existing user, to try sharing on one computer."""
    if st.config.no_login_user is None:
        raise NotFound("There is no page at this address.", "Use the menu to get back to the app.")
    db.user_id(con, name)  # an unknown name is refused with a suggested fix
    request.session["test_user"] = name
    return RedirectResponse("/settings", status_code=303)

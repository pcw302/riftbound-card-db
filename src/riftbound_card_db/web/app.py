"""The web app: FastAPI pages rendered on the server with Jinja2 templates.

Start it with `uv run riftbound-card-db web`. Pages follow the mockup in design/
(docs/web-design-plan.md); the stylesheets in static/ are copies of design/tokens.css
and design/app.css.

Who is signed in is kept in a signed session cookie that holds only the user id.
Every page that needs a user asks for `current_user` (web/deps.py), so all the pages
share one sign-in check, and collection reads and writes still go through collection/db.py.

This module only puts the app together; the pages live in routes/, what they share in
deps.py, and the error pages in error_pages.py.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.middleware.gzip import GZipMiddleware

from riftbound_card_db.web import scanning
from riftbound_card_db.web.auth import GoogleLogin, LoginProvider
from riftbound_card_db.web.config import WebConfig
from riftbound_card_db.web.deps import AppState
from riftbound_card_db.web.error_pages import install_error_handlers
from riftbound_card_db.web.routes import admin, auth, bulk_add, catalog, collection, decks, scan, sharing, trading
from riftbound_card_db.web.sessions import ClockSafeSessionMiddleware

HERE = Path(__file__).parent
SESSION_DAYS = 30

# Sent with every response (added 2026-12-02 after a security review):
# - X-Frame-Options DENY: no other site may show these pages inside a frame, where a
#   hidden page could trick someone into pressing a button ("clickjacking").
# - X-Content-Type-Options nosniff: a browser treats a file only as the type we say,
#   never guesses (an uploaded photo can't be run as a script).
# - Referrer-Policy same-origin: other sites (such as Riot's picture CDN) aren't told which
#   page of this app someone was on; the app's own pages still see it.
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


class KeptFiles(StaticFiles):
    """Static files whose contents never change at the same address, so browsers may keep them
    for a year without asking again. True for card pictures: their names come from the CDN's
    content hash, and thumbnails also sit in a folder named after their size. Without this,
    every visit re-asks for each of the 96 pictures on a page."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def create_app(config: WebConfig, login: LoginProvider | None = None, scanner: scanning.Scanner | None = None) -> FastAPI:
    """scanner: the loaded recognition models (`cli web` passes them); without one,
    every page works except scanning, which says how to fix it."""
    app = FastAPI(title="Riftdex", docs_url=None, redoc_url=None, openapi_url=None)
    # Read back by deps.app_state(), which hands it to routes as a typed `State`.
    app.state.riftdex = AppState(config, config.paths, login or GoogleLogin(config), scanner)
    app.add_middleware(
        ClockSafeSessionMiddleware,  # Starlette's, but survives the clock stepping back (sessions.py)
        secret_key=config.session_secret,
        max_age=SESSION_DAYS * 24 * 60 * 60,
        # "lax": the browser sends the cookie when Google redirects back here (a normal
        # link), but not with forms posted from other sites, which stops them signing you out.
        same_site="lax",
        https_only=config.https,  # over HTTPS, never send the cookie unencrypted
    )
    # Compress pages, styles and scripts for browsers that accept it (all do): a collection
    # page shrinks about 8x, which matters because the site is served from a home upload
    # line. Pictures and fonts are already compressed and Starlette skips them by default.
    # (Compression can leak a secret repeated in a page next to text an attacker controls,
    # "BREACH"; these pages hold no such secret: forms are checked by origin, not tokens.)
    app.add_middleware(GZipMiddleware, minimum_size=1000)

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    # Card pictures downloaded by `update` (data/images/). They are public catalog
    # pictures, not user data, so they need no sign-in. check_dir=False: the app still
    # starts before the first `update`, and tiles then show the card name instead.
    app.mount("/images", KeptFiles(directory=config.paths.images, check_dir=False), name="images")
    # Their small copies for the card grids (catalog/images.py make_thumbnails).
    app.mount("/thumbs", KeptFiles(directory=config.paths.thumbs, check_dir=False), name="thumbs")
    install_error_handlers(app)
    for router in (admin.router, auth.router, bulk_add.router, catalog.router, collection.router, decks.router, scan.router, sharing.router, trading.router):
        app.include_router(router)
    return app

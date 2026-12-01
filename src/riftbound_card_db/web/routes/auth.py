"""Signing in and out (Google OAuth2, see docs/google-login.md), and the home page."""

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from riftbound_card_db.collection import db
from riftbound_card_db.errors import PermissionDenied
from riftbound_card_db.web.auth import LoginFailed
from riftbound_card_db.web.deps import Database, SignedIn, State, page

router = APIRouter()


def safe_next(path: str | None) -> str:
    """Where to go after signing in. Only paths on this site are allowed: "//evil.com"
    or "https://evil.com" would send someone off-site straight after they sign in."""
    if path and path.startswith("/") and not path.startswith("//"):
        return path
    return "/"


@router.get("/")
def home(user: SignedIn) -> Response:
    return RedirectResponse("/collection", status_code=303)


@router.get("/privacy")
def privacy_notice(request: Request) -> Response:
    return page(request, "privacy.html", None)


@router.get("/terms")
def terms_of_service(request: Request) -> Response:
    return page(request, "terms.html", None)


@router.get("/login")
def login_page(request: Request, st: State) -> Response:
    if "user_id" in request.session or st.config.no_login_user is not None:
        return RedirectResponse("/", status_code=303)
    return page(request, "login.html", None)


@router.get("/login/google")
async def login_google(request: Request, st: State) -> Response:
    return await st.login.start(request, f"{st.config.public_url}/auth/google")


@router.get("/auth/google")
async def auth_google(request: Request, st: State, con: Database) -> Response:
    try:
        account = await st.login.finish(request)
    except LoginFailed as e:
        return page(request, "login.html", None, status_code=400, error=str(e))
    try:
        user_id = db.user_for_google_account(con, account.subject, account.email, account.email_verified,
                                             create_new=st.config.open_signup)
    except PermissionDenied as e:  # invite-only and not invited: say so on the sign-in page
        return page(request, "login.html", None, status_code=403, error=f"{e.message} {e.fix}")
    next_path = safe_next(request.session.get("next"))
    # A fresh session on every sign-in, so a cookie set before signing in can't be
    # reused afterwards ("session fixation").
    request.session.clear()
    request.session["user_id"] = user_id
    return RedirectResponse(next_path, status_code=303)


@router.post("/logout")
def logout(request: Request) -> Response:
    request.session.clear()
    return RedirectResponse("/login", status_code=303)

"""Signing in with Google (OAuth2 with OpenID Connect).

The flow, in the order it happens:
  1. /login/google sends the browser to Google, with a random `state` (stored in the
     session cookie) so we can tell Google's answer belongs to this browser.
  2. The person signs in at Google; we never see their password.
  3. Google sends the browser back to /auth/google with a one-time code. Authlib checks
     the state, swaps the code for tokens directly with Google, and checks the signed
     ID token, which says who the person is (`sub`, `email`, `email_verified`).

The app only talks to a LoginProvider, so tests can use a fake one without a network.
"""

from dataclasses import dataclass
from typing import Protocol

from authlib.integrations.base_client import OAuthError
from authlib.integrations.starlette_client import OAuth
from starlette.requests import Request
from starlette.responses import Response

from riftbound_card_db.web.config import WebConfig

# Google publishes its addresses and signing keys here; Authlib reads them from it.
GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"


class LoginFailed(Exception):
    """Signing in didn't work (cancelled, expired, or Google refused)."""


@dataclass(frozen=True)
class Account:
    """Who the sign-in service says the person is."""

    subject: str  # the service's permanent id for the account
    email: str
    email_verified: bool


class LoginProvider(Protocol):
    async def start(self, request: Request, redirect_uri: str) -> Response: ...

    async def finish(self, request: Request) -> Account: ...


class GoogleLogin:
    def __init__(self, config: WebConfig) -> None:
        self.public_url = config.public_url
        self.oauth = OAuth()
        self.oauth.register(
            "google",
            client_id=config.google_client_id,
            client_secret=config.google_client_secret,
            server_metadata_url=GOOGLE_METADATA_URL,
            # openid = tell us who signed in; email = their address. Nothing else is asked for.
            client_kwargs={"scope": "openid email"},
        )

    async def start(self, request: Request, redirect_uri: str) -> Response:
        response: Response = await self.oauth.google.authorize_redirect(request, redirect_uri)
        return response

    async def finish(self, request: Request) -> Account:
        try:
            token = await self.oauth.google.authorize_access_token(request)
        except OAuthError as e:
            raise LoginFailed(self.explain(e)) from e
        info = token.get("userinfo") or {}
        if not info.get("sub") or not info.get("email"):
            raise LoginFailed("Google didn't say which account signed in.")
        return Account(subject=str(info["sub"]), email=str(info["email"]), email_verified=bool(info.get("email_verified")))

    def explain(self, error: OAuthError) -> str:
        """Authlib's message, in words that say what to do, for the failures people actually hit."""
        if error.error == "mismatching_state":
            # The random `state` lives in the session cookie, and browsers keep cookies per
            # address: starting at 127.0.0.1 and coming back to localhost loses it.
            return (f"The sign-in came back to a different address or browser session. Open {self.public_url} "
                    "(exactly that address) and sign in again.")
        if error.error == "access_denied":
            return "The sign-in was cancelled at Google."
        return error.description or error.error or "Google refused the sign-in."

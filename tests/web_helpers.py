"""Shared helpers for the web app tests: a fake Google sign-in and a test configuration.
Kept out of conftest.py so tests that don't touch the web app don't import FastAPI."""

from pathlib import Path

from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from riftbound_card_db.web.auth import Account, LoginFailed
from riftbound_card_db.web.config import WebConfig


class FakeGoogle:
    """Skips Google: /login/google goes straight back to /auth/google as `account`."""

    def __init__(self) -> None:
        self.account: Account | None = Account("google-1", "Alex@Example.com", email_verified=True)
        self.redirect_uri = ""

    async def start(self, request: Request, redirect_uri: str) -> Response:
        self.redirect_uri = redirect_uri
        return RedirectResponse("/auth/google", status_code=303)

    async def finish(self, request: Request) -> Account:
        if self.account is None:
            raise LoginFailed("You cancelled.")
        return self.account


def make_config(data_dir: Path, public_url: str = "http://localhost:8000") -> WebConfig:
    return WebConfig("id", "secret", public_url, "test-session-secret", data_dir)


def sign_in(client: TestClient) -> None:
    client.get("/login/google")

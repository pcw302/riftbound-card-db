"""The web app's sign-in, with a fake Google so no network is needed."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.web.app import create_app, safe_next
from riftbound_card_db.web.auth import Account, LoginFailed
from riftbound_card_db.web.config import WebConfig, load_config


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


@pytest.fixture
def google() -> FakeGoogle:
    return FakeGoogle()


@pytest.fixture
def client(tmp_path: Path, google: FakeGoogle) -> TestClient:
    return TestClient(create_app(make_config(tmp_path), login=google))


def sign_in(client: TestClient) -> None:
    client.get("/login/google")


def test_pages_need_signing_in(client: TestClient) -> None:
    for path in ["/", "/scan", "/collection", "/shared", "/settings"]:
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303, path
        assert response.headers["location"] == "/login"


def test_login_page(client: TestClient) -> None:
    response = client.get("/login")
    assert response.status_code == 200
    assert "Sign in with Google" in response.text
    assert 'class="nav"' not in response.text  # no navigation before signing in


def test_sign_in_creates_a_user_and_returns_to_the_page_asked_for(
    client: TestClient, google: FakeGoogle, tmp_path: Path
) -> None:
    client.get("/settings")  # not signed in: remembered, then sent to /login
    response = client.get("/login/google")
    assert response.url.path == "/settings"
    assert "Signed in with Google as <b" in response.text and ">alex</b>" in response.text
    assert google.redirect_uri == "http://localhost:8000/auth/google"
    con = db.connect(tmp_path / "collection.db")
    assert db.users_with_emails(con) == [("me", None), ("alex", "alex@example.com")]


def test_every_signed_in_page_shows_the_navigation(client: TestClient) -> None:
    sign_in(client)
    for path in ["/scan", "/collection", "/shared", "/settings"]:
        response = client.get(path)
        assert response.status_code == 200, path
        assert 'class="nav"' in response.text
        assert f'href="{path}" class="active" aria-current="page"' in response.text


def test_signing_in_again_is_the_same_user(client: TestClient, tmp_path: Path) -> None:
    sign_in(client)
    client.post("/logout")
    sign_in(client)
    assert db.user_names(db.connect(tmp_path / "collection.db")) == ["me", "alex"]


def test_a_verified_email_claims_an_existing_user(client: TestClient, tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    db.set_email(con, "me", "alex@example.com")
    sign_in(client)
    assert ">me</b>" in client.get("/settings").text
    assert db.user_names(con) == ["me"]


def test_an_unverified_email_cannot_claim_a_user(client: TestClient, google: FakeGoogle, tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    db.set_email(con, "me", "alex@example.com")
    google.account = Account("google-2", "alex@example.com", email_verified=False)
    sign_in(client)
    assert ">alex</b>" in client.get("/settings").text
    assert db.users_with_emails(con) == [("me", "alex@example.com"), ("alex", None)]


def test_sign_out(client: TestClient) -> None:
    sign_in(client)
    response = client.post("/logout")
    assert response.url.path == "/login"
    assert client.get("/settings", follow_redirects=False).status_code == 303


def test_a_failed_sign_in_says_why(client: TestClient, google: FakeGoogle) -> None:
    google.account = None
    response = client.get("/login/google")
    assert response.status_code == 400
    assert "You cancelled." in response.text


def test_a_deleted_user_is_signed_out(client: TestClient, tmp_path: Path) -> None:
    sign_in(client)
    con = db.connect(tmp_path / "collection.db")
    with con:
        con.execute("DELETE FROM users WHERE name = 'alex'")
    assert client.get("/settings", follow_redirects=False).status_code == 303


def test_a_forged_session_cookie_is_ignored(client: TestClient) -> None:
    client.cookies.set("session", "eyJ1c2VyX2lkIjogMX0=.forged.signature")  # {"user_id": 1} without a valid signature
    assert client.get("/settings", follow_redirects=False).status_code == 303


def test_https_marks_the_cookie_secure(tmp_path: Path, google: FakeGoogle) -> None:
    client = TestClient(create_app(make_config(tmp_path, "https://riftdex.example"), login=google), base_url="https://testserver")
    response = client.get("/settings", follow_redirects=False)  # remembers the page: sets the cookie
    assert "secure" in response.headers["set-cookie"].lower()
    client.get("/login/google", follow_redirects=False)
    assert google.redirect_uri == "https://riftdex.example/auth/google"


@pytest.mark.parametrize(
    ("asked", "goes_to"),
    [("/collection", "/collection"), (None, "/"), ("//evil.example", "/"), ("https://evil.example", "/")],
)
def test_after_sign_in_only_pages_on_this_site(asked: str | None, goes_to: str) -> None:
    assert safe_next(asked) == goes_to


def test_static_files(client: TestClient) -> None:
    assert client.get("/static/tokens.css").status_code == 200


# --- Settings (.env) -------------------------------------------------------------------


def test_missing_keys_say_how_to_fix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    with pytest.raises(PipelineError, match="GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET") as error:
        load_config(tmp_path / ".env", tmp_path)
    assert "docs/google-login.md" in error.value.fix


def test_config_from_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "from-environment")  # the environment wins over .env
    (tmp_path / ".env").write_text("GOOGLE_CLIENT_ID=abc\nGOOGLE_CLIENT_SECRET=from-file\n")
    config = load_config(tmp_path / ".env", tmp_path)
    assert (config.google_client_id, config.google_client_secret) == ("abc", "from-environment")
    assert config.public_url == "http://localhost:8000"
    # The session secret is made once and kept, so restarting doesn't sign everyone out.
    assert load_config(tmp_path / ".env", tmp_path).session_secret == config.session_secret
    assert (tmp_path / "session_secret").stat().st_mode & 0o077 == 0


def test_a_lan_address_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("GOOGLE_CLIENT_ID=a\nGOOGLE_CLIENT_SECRET=b\nPUBLIC_URL=http://192.168.1.20:8000\n")
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    with pytest.raises(PipelineError, match="only signs people in to localhost or https"):
        load_config(tmp_path / ".env", tmp_path)

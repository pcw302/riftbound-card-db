"""The web app's sign-in and pages, with a fake Google so no network is needed."""

import asyncio
import re
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image
from authlib.integrations.base_client import MismatchingStateError, OAuthError
from fastapi.testclient import TestClient

from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.routes.auth import safe_next
from riftbound_card_db.web.auth import Account, GoogleLogin, LoginFailed
from riftbound_card_db.web.config import load_config, no_login_config
from conftest import fake_tcgcsv, make_card, write_raw
from web_helpers import LOCAL, FakeGoogle, make_config, sign_in

CLIENT_ID = "1234-abcd.apps.googleusercontent.com"  # the shape of a real Google client ID


@pytest.fixture
def client(tmp_path: Path, google: FakeGoogle) -> TestClient:
    return TestClient(create_app(make_config(tmp_path), login=google))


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
    assert "Your user name is <b" in response.text and ">alex</b>" in response.text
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


def test_pages_and_styles_are_compressed_but_pictures_are_not(client: TestClient, tmp_path: Path) -> None:
    gzip = {"Accept-Encoding": "gzip"}
    assert client.get("/static/web.css", headers=gzip).headers.get("content-encoding") == "gzip"
    assert client.get("/login", headers=gzip).headers.get("content-encoding") == "gzip"
    assert client.get("/static/web.css", headers={"Accept-Encoding": "identity"}).headers.get("content-encoding") is None
    (tmp_path / "images").mkdir(exist_ok=True)
    Image.new("RGB", (300, 400), (200, 40, 40)).save(tmp_path / "images" / "pic.jpg")  # already compressed
    picture = client.get("/images/pic.jpg", headers=gzip)
    assert picture.status_code == 200 and picture.headers.get("content-encoding") is None


def test_static_files(client: TestClient) -> None:
    assert client.get("/static/tokens.css").status_code == 200


def test_no_login_test_mode_skips_signing_in(tmp_path: Path) -> None:
    db.connect(tmp_path / "collection.db")  # creates the user "me"
    client = TestClient(create_app(no_login_config("me", tmp_path), login=FakeGoogle()), base_url=LOCAL)
    assert client.get("/collection").status_code == 200
    assert client.get("/login", follow_redirects=False).headers["location"] == "/"
    text = client.get("/settings").text
    assert "Test mode" in text and ">me</b>" in text and "Sign out" not in text


# --- My collection ---------------------------------------------------------------------


@pytest.fixture
def owned(client: TestClient, tmp_path: Path) -> sqlite3.Connection:
    """Signs alex in and gives them 2 Loyal Pup, 1 Fury Bolt and 3 Altar to Unity
    (a Calm + Mind card), plus one card the catalog no longer has."""
    cards = [
        make_card(1, name="Loyal Pup", **{"classification.domain": ["Chaos"]}),
        make_card(2, name="Fury Bolt", **{"classification.type": "Spell", "classification.rarity": "Rare"}),
        make_card(3, name="Altar to Unity", **{"classification.domain": ["Calm", "Mind"],
                                                 "classification.type": "Gear", "classification.rarity": "Epic"}),
        make_card(4, name="Not Owned"),
    ]
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), tmp_path / "catalog.db")
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "c1.jpg").write_bytes(b"jpeg")  # only Loyal Pup's picture is downloaded
    sign_in(client)
    con = db.connect(tmp_path / "collection.db")
    alex = db.user_id(con, "alex")
    db.add_cards(con, alex, alex, ["c1", "c1", "c2", "c3", "c3", "c3"], tmp_path / "catalog.db")
    with con:
        db._add_copies_sql(con, alex, {("gone", "normal"): 1})  # skips the catalog check, like a card removed by an update
    return con


def names_shown(html: str) -> list[str]:
    return re.findall(r'<div class="name" title="([^"]+)"', html)


def test_an_empty_collection_suggests_scanning(client: TestClient) -> None:
    sign_in(client)
    text = client.get("/collection").text
    assert "No cards yet." in text and 'href="/scan"' in text


def test_collection_shows_owned_cards(client: TestClient, owned: sqlite3.Connection) -> None:
    text = client.get("/collection").text
    # In the Cards page's order (here one set, so by collector number); Not Owned is absent.
    assert names_shown(text) == ["Loyal Pup", "Fury Bolt", "Altar to Unity"]
    cards_page = re.findall(r'<a class="tile compact" title="([^"]+)"', client.get("/cards").text)
    owned_on_cards_page = [n for n in cards_page if n != "Not Owned"]
    assert names_shown(text) == owned_on_cards_page
    assert "6 cards · 3 unique" in text
    assert "×3" in text and "×1" not in text  # a single copy shows no count
    assert '<img src="/images/c1.jpg"' in text and "/images/c2.jpg" not in text  # c2 isn't downloaded
    assert "--domain:var(--calm);--domain-2:var(--mind);" in text  # two-domain strip
    assert "no longer in the catalog (gone)" in text


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("q=PUP", ["Loyal Pup"]),
        ("domain=Mind", ["Altar to Unity"]),
        ("domain=Fury&domain=Chaos", ["Loyal Pup", "Fury Bolt"]),
        ("type=Spell", ["Fury Bolt"]),
        ("sort=qty", ["Altar to Unity", "Loyal Pup", "Fury Bolt"]),
        ("sort=rarity", ["Altar to Unity", "Fury Bolt", "Loyal Pup"]),
        ("sort=name", ["Altar to Unity", "Fury Bolt", "Loyal Pup"]),
        ("domain=Purple&type=Nope&sort=nope", ["Loyal Pup", "Fury Bolt", "Altar to Unity"]),  # ignored: set order
    ],
)
def test_collection_filters(client: TestClient, owned: sqlite3.Connection, query: str, expected: list[str]) -> None:
    assert names_shown(client.get(f"/collection?{query}").text) == expected


def test_filters_are_kept_in_the_form(client: TestClient, owned: sqlite3.Connection) -> None:
    text = client.get("/collection?q=pup&domain=Chaos&sort=qty").text
    assert 'value="pup"' in text
    assert 'value="Chaos" checked' in text
    assert '<option value="qty" selected>' in text
    assert "2 cards · 1 unique (of 3" in text


def test_nothing_matching_says_so(client: TestClient, owned: sqlite3.Connection) -> None:
    assert "No cards match." in client.get("/collection?q=zzz").text


def test_card_images_are_served(client: TestClient, owned: sqlite3.Connection) -> None:
    assert client.get("/images/c1.jpg").content == b"jpeg"


def test_collection_value_and_price_sort(client: TestClient, owned: sqlite3.Connection, tmp_path: Path) -> None:
    from riftbound_card_db.catalog.prices import build_prices, fetch_prices

    assert "No prices yet" in client.get("/collection").text
    # c1 (Loyal Pup): normal $0.25; c2 (Fury Bolt): only sold foil, $120; c3 (Altar): no price.
    build_prices(fetch_prices(tmp_path / "raw_prices", fake_tcgcsv()), tmp_path / "prices.db")
    text = client.get("/collection").text
    assert "<b>$120.50</b><span>est. value</span>" in text  # 2 x $0.25 + 1 x $120 (normal falls back to foil)
    # 3 Altar to Unity + the 1 card no longer in the catalog have no price.
    assert "4 cards without a TCGplayer price." in text and "updated 21 Oct 2026" in text
    assert '<div class="price">$120.00</div>' in text
    assert names_shown(client.get("/collection?sort=price").text) == ["Fury Bolt", "Loyal Pup", "Altar to Unity"]
    assert "Cards shown: <b>$0.50</b>." in client.get("/collection?q=pup").text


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
    (tmp_path / ".env").write_text(f"GOOGLE_CLIENT_ID={CLIENT_ID}\nGOOGLE_CLIENT_SECRET=from-file\n")
    config = load_config(tmp_path / ".env", tmp_path)
    assert (config.google_client_id, config.google_client_secret) == (CLIENT_ID, "from-environment")
    assert config.public_url == "http://localhost:8000"
    assert not config.open_signup  # invite-only unless .env says otherwise
    # The session secret is made once and kept, so restarting doesn't sign everyone out.
    assert load_config(tmp_path / ".env", tmp_path).session_secret == config.session_secret
    assert (tmp_path / "session_secret").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("client_id, secret, message", [
    ("1234-abcd", "GOCSPX-x", "doesn't look like a Google client ID"),  # half pasted
    ("GOCSPX-x", CLIENT_ID, "swapped"),
    ("1234 -abcd.apps.googleusercontent.com", "GOCSPX-x", "contains a space"),
])
def test_mistyped_google_keys_are_caught(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                         client_id: str, secret: str, message: str) -> None:
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_URL"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f'GOOGLE_CLIENT_ID="{client_id}"\nGOOGLE_CLIENT_SECRET="{secret}"\n')
    with pytest.raises(PipelineError, match=message):
        load_config(tmp_path / ".env", tmp_path)


def test_a_lan_address_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("GOOGLE_CLIENT_ID=a\nGOOGLE_CLIENT_SECRET=b\nPUBLIC_URL=http://192.168.1.20:8000\n")
    monkeypatch.delenv("PUBLIC_URL", raising=False)
    with pytest.raises(PipelineError, match="only signs people in to localhost or https"):
        load_config(tmp_path / ".env", tmp_path)



@pytest.mark.parametrize("value, expected", [("true", True), ("False", False), (" TRUE ", True)])
def test_open_signup_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str, expected: bool) -> None:
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_URL", "OPEN_SIGNUP"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f"GOOGLE_CLIENT_ID={CLIENT_ID}\nGOOGLE_CLIENT_SECRET=s\nOPEN_SIGNUP={value}\n")
    assert load_config(tmp_path / ".env", tmp_path).open_signup is expected


@pytest.mark.parametrize("line, expected", [("", False), ("KEEP_UPLOADS=true\n", True), ("KEEP_UPLOADS=false\n", False)])
def test_keep_uploads_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, expected: bool) -> None:
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_URL", "KEEP_UPLOADS"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f"GOOGLE_CLIENT_ID={CLIENT_ID}\nGOOGLE_CLIENT_SECRET=s\n{line}")
    assert load_config(tmp_path / ".env", tmp_path).keep_uploads is expected


def test_a_misspelt_keep_uploads_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_URL", "KEEP_UPLOADS"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f"GOOGLE_CLIENT_ID={CLIENT_ID}\nGOOGLE_CLIENT_SECRET=s\nKEEP_UPLOADS=ture\n")
    with pytest.raises(PipelineError, match="KEEP_UPLOADS is 'ture'"):
        load_config(tmp_path / ".env", tmp_path)


def test_a_misspelt_open_signup_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_URL", "OPEN_SIGNUP"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f"GOOGLE_CLIENT_ID={CLIENT_ID}\nGOOGLE_CLIENT_SECRET=s\nOPEN_SIGNUP=yes\n")
    with pytest.raises(PipelineError, match="only be true or false") as error:
        load_config(tmp_path / ".env", tmp_path)
    assert "OPEN_SIGNUP=false" in error.value.fix


def test_invite_only_lets_in_only_linked_accounts(tmp_path: Path, google: FakeGoogle) -> None:
    """With OPEN_SIGNUP off, a stranger's Google account is turned away (and no user is
    made), while an account an admin linked with `user email` signs in as that user."""
    client = TestClient(create_app(replace(make_config(tmp_path), open_signup=False), login=google))
    r = client.get("/login/google")
    assert r.status_code == 403 and "alex@example.com hasn&#39;t been invited" in r.text
    assert "Ask the app&#39;s admin to invite you" in r.text
    con = db.connect(tmp_path / "collection.db")
    assert db.user_names(con) == ["me"]
    assert client.get("/collection", follow_redirects=False).headers["location"] == "/login"
    db.add_user(con, "alex-r")
    db.set_email(con, "alex-r", "alex@example.com")
    client.get("/login/google")
    assert "alex-r" in client.get("/settings").text


# --- Error pages ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "status", "message"),
    [
        ("get", "/no-such-page", 404, "There is no page at this address."),
        ("post", "/collection", 405, "This address can&#39;t be used that way."),
        ("post", "/share", 400, "The form was missing or had a wrong value for: viewer."),
        ("post", "/scan", 400, "The form was missing or had a wrong value for: photo."),
    ],
)
def test_errors_are_pages_with_a_fix_and_the_navigation(
    client: TestClient, method: str, path: str, status: int, message: str
) -> None:
    sign_in(client)
    response = getattr(client, method)(path)
    assert response.status_code == status
    assert response.headers["content-type"].startswith("text/html")  # not FastAPI's JSON
    assert message in response.text and "Suggested fix:" in response.text
    assert 'class="nav"' in response.text  # signed in: you can carry on from the error


def test_an_error_page_before_signing_in_has_no_navigation(client: TestClient) -> None:
    response = client.get("/no-such-page")
    assert response.status_code == 404 and 'class="nav"' not in response.text


def test_a_crash_is_a_page_not_a_traceback(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in(client)

    def broken(con: sqlite3.Connection, viewer_id: int) -> list[db.Share]:
        raise RuntimeError("database on fire")

    monkeypatch.setattr(db, "shared_with", broken)
    crashing = TestClient(client.app, raise_server_exceptions=False, cookies=client.cookies)
    response = crashing.get("/shared")
    assert response.status_code == 500
    assert "Something went wrong in the app." in response.text and "database on fire" not in response.text


@pytest.mark.parametrize("error, says", [
    (MismatchingStateError(), "Open http://localhost:8000 (exactly that address)"),
    (OAuthError(error="access_denied"), "cancelled"),
    (OAuthError(error="invalid_client", description="The OAuth client was not found."), "client was not found"),
])
def test_google_errors_are_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OAuthError, says: str) -> None:
    login = GoogleLogin(make_config(tmp_path))

    async def refuse(request: object) -> None:
        raise error

    monkeypatch.setattr(login.oauth.google, "authorize_access_token", refuse)  # no network: Google "answers" `error`
    with pytest.raises(LoginFailed, match=re.escape(says)):
        asyncio.run(login.finish(None))  # type: ignore[arg-type]  # the request isn't used once refuse() raises


def test_test_mode_refuses_requests_through_a_tunnel(tmp_path: Path) -> None:
    """A tunnel (Tailscale Funnel) connects from localhost, so `--host` alone can't keep test
    mode private: requests for another address, or with proxy headers, are refused."""
    db.connect(tmp_path / "collection.db")
    app = create_app(no_login_config("me", tmp_path))
    local = TestClient(app, base_url=LOCAL)
    assert local.get("/collection").status_code == 200
    assert TestClient(app, base_url="http://127.0.0.1:8000").get("/collection").status_code == 200
    funnel = TestClient(app, base_url="https://riftdex.tailfeaf7c.ts.net")
    r = funnel.get("/collection")
    assert r.status_code == 403 and "only works on this computer" in r.text and "tailscale funnel" in r.text
    for header in ("X-Forwarded-For", "Tailscale-Funnel-Request", "Forwarded", "CF-Connecting-IP"):
        r = local.get("/collection", headers={header: "1"})
        assert r.status_code == 403, header
    # Also every page that acts as the user, e.g. the admin actions and switching user.
    assert funnel.post("/test-user", data={"name": "me"}).status_code == 403


@pytest.mark.parametrize("line, expected", [("", True), ("IMAGES_FROM_RIOT=false\n", False), ("IMAGES_FROM_RIOT=true\n", True)])
def test_images_from_riot_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, expected: bool) -> None:
    """On unless .env turns it off (the other yes/no settings are off unless turned on)."""
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_URL", "IMAGES_FROM_RIOT"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f"GOOGLE_CLIENT_ID={CLIENT_ID}\nGOOGLE_CLIENT_SECRET=s\n{line}")
    assert load_config(tmp_path / ".env", tmp_path).images_from_riot is expected


def test_a_misspelt_images_from_riot_says_its_default_is_true(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_URL", "IMAGES_FROM_RIOT"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f"GOOGLE_CLIENT_ID={CLIENT_ID}\nGOOGLE_CLIENT_SECRET=s\nIMAGES_FROM_RIOT=1\n")
    with pytest.raises(PipelineError, match="only be true or false") as error:
        load_config(tmp_path / ".env", tmp_path)
    assert "IMAGES_FROM_RIOT=true (card pictures from Riot's CDN, the default)" in error.value.fix

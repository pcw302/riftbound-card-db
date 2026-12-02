"""The web app's settings: the Google sign-in keys and the address people use.

They are read from `.env` in the project folder (never committed: it holds a secret),
and a variable set in the environment wins over the file. `.env.example` lists them.
"""

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DATA_DIR, PROJECT_ROOT, DataPaths
from riftbound_card_db.web.pictures import Pictures

ENV_FILE = PROJECT_ROOT / ".env"
REQUIRED = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")
DEFAULT_PUBLIC_URL = "http://localhost:8000"
# Every Google OAuth client ID ends like this, e.g. "1234-abcd.apps.googleusercontent.com".
CLIENT_ID_END = ".apps.googleusercontent.com"
CLIENT_FIX = "Copy it again from Google Auth Platform → Clients → your client (docs/google-login.md, step 5)."


@dataclass(frozen=True)
class WebConfig:
    google_client_id: str
    google_client_secret: str
    # The address in the browser's address bar. Google sends people back to
    # PUBLIC_URL/auth/google after they sign in, so it must match a redirect URI
    # registered in the Google Cloud console exactly.
    public_url: str
    # Signs the session cookie, so nobody can edit it to pretend to be another user.
    session_secret: str
    data_dir: Path
    # TEMPORARY test mode (`web --no-login`): nobody signs in and every visitor is this
    # user. Only for trying the app on this computer before Google sign-in is set up.
    no_login_user: str | None = None
    # OPEN_SIGNUP in .env. False (the default): invite-only, a Google account only gets in
    # once an admin has linked it to a user with `user email`. True: any Google account that
    # signs in gets a new, empty user named after its email (before the @).
    open_signup: bool = False
    # KEEP_UPLOADS in .env. True: every photo sent to /scan is kept in data/uploads/ with
    # what the scanner found, for training later (web/uploads.py). Only for testers who
    # know; False (the default) keeps only the photos of saved scans, as before.
    keep_uploads: bool = False
    # IMAGES_FROM_RIOT in .env. True (the default): card pictures load from Riot's image CDN
    # where they come from there (web/pictures.py). False: every picture from data/, as before.
    images_from_riot: bool = True

    @property
    def paths(self) -> DataPaths:
        return DataPaths(self.data_dir)

    @property
    def pictures(self) -> Pictures:
        return Pictures(self.paths.images, self.paths.thumbs, self.images_from_riot)

    @property
    def https(self) -> bool:
        return self.public_url.startswith("https://")


def session_secret(data_dir: Path) -> str:
    """A random secret made on first start and kept in data/session_secret.

    Kept in a file so restarting the app doesn't sign everyone out; made by the app
    so there is one less thing to set up by hand.
    """
    path = DataPaths(data_dir).session_secret
    if not path.exists():
        data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_urlsafe(32))
        path.chmod(0o600)  # only your own account can read it
    return path.read_text().strip()


def load_config(env_file: Path = ENV_FILE, data_dir: Path = DATA_DIR) -> WebConfig:
    values = {key: value for key, value in dotenv_values(env_file).items() if value}
    values.update({key: value for key, value in os.environ.items() if value})
    missing = [key for key in REQUIRED if key not in values]
    if missing:
        start = f"Fill them in in {env_file}" if env_file.is_file() else f"Copy .env.example to {env_file} and fill it in"
        raise PipelineError(
            f"The web app needs Google sign-in keys; missing: {', '.join(missing)}.",
            f"{start}; docs/google-login.md shows how to get the keys.",
        )
    public_url = values.get("PUBLIC_URL", DEFAULT_PUBLIC_URL).rstrip("/")
    if not public_url.startswith(("http://localhost", "http://127.0.0.1", "https://")):
        raise PipelineError(
            f"PUBLIC_URL is {public_url!r}, but Google only signs people in to localhost or https:// addresses.",
            "Use http://localhost:8000 on this computer, or an HTTPS tunnel address for phones (docs/google-login.md).",
        )
    check_google_keys(values["GOOGLE_CLIENT_ID"], values["GOOGLE_CLIENT_SECRET"])
    open_signup = true_or_false(values, "OPEN_SIGNUP", "invite-only")
    keep_uploads = true_or_false(values, "KEEP_UPLOADS", "keep only the photos of saved scans")
    images_from_riot = true_or_false(values, "IMAGES_FROM_RIOT", "card pictures from Riot's CDN", default=True)
    return WebConfig(
        google_client_id=values["GOOGLE_CLIENT_ID"],
        google_client_secret=values["GOOGLE_CLIENT_SECRET"],
        public_url=public_url,
        session_secret=session_secret(data_dir),
        data_dir=data_dir,
        open_signup=open_signup,
        keep_uploads=keep_uploads,
        images_from_riot=images_from_riot,
    )


def true_or_false(values: dict[str, str], key: str, means: str, default: bool = False) -> bool:
    """A yes/no setting from .env, `default` when missing. Anything but true/false is refused,
    so a typo like `ture` never quietly means false. `means`: what the default does."""
    value = values.get(key, str(default)).strip().lower()
    if value not in ("true", "false"):
        raise PipelineError(f"{key} is {value!r}, but it can only be true or false.",
                            f"In .env, set {key}={str(default).lower()} ({means}, the default) "
                            f"or {key}={str(not default).lower()}.")
    return value == "true"


def check_google_keys(client_id: str, client_secret: str) -> None:
    """Catch the usual copy-paste mistakes now, with a fix, rather than as Google's vaguer
    `invalid_client` error after someone has already tried to sign in."""
    if client_secret.endswith(CLIENT_ID_END):
        raise PipelineError("GOOGLE_CLIENT_SECRET holds a client ID: the two values are swapped.",
                            "In .env, put the value ending in .apps.googleusercontent.com in GOOGLE_CLIENT_ID.")
    if not client_id.endswith(CLIENT_ID_END):
        raise PipelineError(f"GOOGLE_CLIENT_ID doesn't look like a Google client ID (they end in {CLIENT_ID_END}).",
                            CLIENT_FIX)
    if any(character.isspace() for character in client_id + client_secret):
        raise PipelineError("The Google client ID or secret in .env contains a space or line break.", CLIENT_FIX)


def no_login_config(user: str, data_dir: Path = DATA_DIR, port: int = 8000) -> WebConfig:
    """Settings for `web --no-login`: no Google keys needed, everyone is `user`."""
    return WebConfig(
        google_client_id="",
        google_client_secret="",
        # No Google redirect to match in test mode, so the address simply follows --port.
        public_url=f"http://localhost:{port}",
        session_secret=session_secret(data_dir),
        data_dir=data_dir,
        no_login_user=user,
    )

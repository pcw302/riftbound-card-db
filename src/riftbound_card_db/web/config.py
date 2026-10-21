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

ENV_FILE = PROJECT_ROOT / ".env"
REQUIRED = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")
DEFAULT_PUBLIC_URL = "http://localhost:8000"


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

    @property
    def paths(self) -> DataPaths:
        return DataPaths(self.data_dir)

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
        raise PipelineError(
            f"The web app needs Google sign-in keys; missing: {', '.join(missing)}.",
            f"Copy .env.example to {env_file} and fill it in; docs/google-login.md shows how to get the keys.",
        )
    public_url = values.get("PUBLIC_URL", DEFAULT_PUBLIC_URL).rstrip("/")
    if not public_url.startswith(("http://localhost", "http://127.0.0.1", "https://")):
        raise PipelineError(
            f"PUBLIC_URL is {public_url!r}, but Google only signs people in to localhost or https:// addresses.",
            "Use http://localhost:8000 on this computer, or an HTTPS tunnel address for phones (docs/google-login.md).",
        )
    return WebConfig(
        google_client_id=values["GOOGLE_CLIENT_ID"],
        google_client_secret=values["GOOGLE_CLIENT_SECRET"],
        public_url=public_url,
        session_secret=session_secret(data_dir),
        data_dir=data_dir,
    )


def no_login_config(user: str, data_dir: Path = DATA_DIR) -> WebConfig:
    """Settings for `web --no-login`: no Google keys needed, everyone is `user`."""
    return WebConfig(
        google_client_id="",
        google_client_secret="",
        public_url=DEFAULT_PUBLIC_URL,
        session_secret=session_secret(data_dir),
        data_dir=data_dir,
        no_login_user=user,
    )

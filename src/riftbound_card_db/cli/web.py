"""The `web` command: start the web app."""

import argparse

from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DataPaths


def cmd_web(args: argparse.Namespace, paths: DataPaths) -> None:
    # Imported here: the web app pulls in FastAPI, uvicorn and Authlib, which the
    # other commands don't need.
    import uvicorn

    from riftbound_card_db.web.app import create_app
    from riftbound_card_db.web.config import load_config, no_login_config

    if args.no_login:
        if args.user is None:
            raise PipelineError(
                "--no-login needs to know who everyone is.",
                "Add --user NAME (see `uv run riftbound-card-db user list`).",
            )
        # Without sign-in, anyone who can reach the app is that user, so only this
        # computer may connect.
        if args.host not in ("127.0.0.1", "localhost"):
            raise PipelineError(
                f"--no-login lets anyone who can connect act as {args.user!r}, so it only listens on this computer.",
                "Drop --host, or set up Google sign-in (docs/google-login.md) to open the app to other devices.",
            )
        db.user_id(db.connect(paths.collection_db), args.user)  # fails now if the user doesn't exist
        config = no_login_config(args.user, paths.root, args.port)
        print(f"TEST MODE: no sign-in, everyone is {args.user!r}. Only for this computer.")
    else:
        config = load_config(data_dir=paths.root)
        # The one value that must match Google's console exactly; printing it saves guessing.
        print(f"Google sign-in: {config.public_url}/auth/google must be listed under the client's "
              "Authorized redirect URIs (docs/google-login.md, step 5).")
    from riftbound_card_db.web.scanning import ModelScanner

    print("Loading the recognition models (a few seconds)...")
    scanner = ModelScanner(paths)  # once, here, not on every scan
    print(f"Open {config.public_url} (Ctrl+C to stop).")
    uvicorn.run(create_app(config, scanner=scanner), host=args.host, port=args.port, log_level="warning")

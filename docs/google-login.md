# Signing in with Google

The web app has no passwords of its own. People sign in with their Google account
(OAuth2 with OpenID Connect): Google checks the password and tells the app which
account signed in. The app stores only Google's permanent id for the account and its
email address (`users.google_sub` and `users.email` in `data/collection.db`).

## One-time setup (about 10 minutes)

1. Open <https://console.cloud.google.com/> and create a project (any name, e.g. "Riftdex").
2. Go to **APIs & Services → OAuth consent screen** (shown as **Google Auth Platform** in newer consoles):
   - App name: Riftdex. User type / audience: **External**.
   - Leave it in **Testing**. Only the people listed under **Test users** can sign in
     (up to 100), so add your own Gmail address and your friends' addresses there.
   - No scopes need adding: the app only asks for `openid` and `email`, which need no review.
3. Go to **Credentials** (or **Clients**) → **Create credentials → OAuth client ID**:
   - Application type: **Web application**.
   - Authorized redirect URIs: `http://localhost:8000/auth/google`.
     Add your HTTPS tunnel address too if you use one (see below).
4. Copy the **Client ID** and **Client secret** into `.env`:

   ```bash
   cp .env.example .env    # then edit .env and paste the two values
   ```

   `.env` is gitignored. Never commit it: the client secret proves that a sign-in
   request really comes from this app.

5. Let your Google account take over the existing collection of `me` (made by the
   command line), instead of starting a new, empty user:

   ```bash
   uv run riftbound-card-db user email me you@gmail.com
   ```

6. Start the app and open <http://localhost:8000>:

   ```bash
   uv run riftbound-card-db web
   ```

## How a Google account becomes a user

`collection/db.py::user_for_google_account` decides, the first time an account signs in:

1. An account that signed in before is found by its Google id, so changing the email later doesn't matter.
2. If a user was given this email with `user email` and isn't linked yet, the account takes over that user.
   This only happens if Google says the email is **verified**; otherwise anyone could claim a user by typing an address.
3. Otherwise a new user is created, named after the part of the email before the `@` (e.g. `pw192764`).
   That name is what `--user` and sharing use on the command line.

After signing in, the app keeps the user id in a signed, `HttpOnly` session cookie for 30 days.
The signing key is made on first start and kept in `data/session_secret` (gitignored).
Deleting that file signs everyone out.

## Using it from a phone

Google only sends people back to `http://localhost` or to an `https://` address.
A phone on your Wi-Fi reaches the laptop at an address like `http://192.168.1.20:8000`,
which Google refuses. Give the app an HTTPS address with a tunnel instead:

- **Tailscale Funnel** (free, the address stays the same): `tailscale funnel 8000` gives
  `https://<computer>.<tailnet>.ts.net`.
- **Cloudflare quick tunnel** (no account needed): `cloudflared tunnel --url http://localhost:8000`
  prints an `https://….trycloudflare.com` address. It changes every time you start it,
  so you would have to update Google's redirect URI each time.

Then set `PUBLIC_URL` in `.env` to that address, add `PUBLIC_URL/auth/google` to the
redirect URIs in the Google console, and restart the app. With an `https://` address the
session cookie is also marked `Secure`, so it is never sent unencrypted.

Anyone who can reach the tunnel address sees the sign-in page, but only your Google test
users can get past it.

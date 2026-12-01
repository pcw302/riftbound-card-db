# Signing in with Google

The web app has no passwords of its own. People sign in with their Google account
(OAuth2 with OpenID Connect): Google checks the password and tells the app which
account signed in. The app stores only Google's permanent id for the account and its
email address (`users.google_sub` and `users.email` in `data/collection.db`).

## Before you set this up

You can try everything except signing in without any of this:
`uv run riftbound-card-db web --no-login --user me` skips sign-in on this computer, and
**Settings → Account → Switch user** lets you act as different users to try sharing
(add users with `uv run riftbound-card-db user add NAME`).

## One-time setup (about 10 minutes)

Google's console moved sign-in settings to a section called **Google Auth Platform**
(older guides say "APIs & Services → OAuth consent screen" and "Credentials").
These steps follow the current layout (checked October 2026).

1. Open <https://console.cloud.google.com/>, sign in, and create a project with the
   project picker at the top (**New project**; any name, e.g. "Riftdex").
2. Open the menu (☰) → **Google Auth Platform**. A new project shows
   "Google Auth Platform not configured yet": click **Get started** and fill in the wizard:
   - **App information:** App name `Riftdex`; User support email: your Gmail address.
   - **Audience:** **External** (so any Google account you choose can sign in, not only
     accounts in a Google Workspace organisation).
   - **Contact information:** your Gmail address.
   - **Finish:** tick the agreement to the Google API Services User Data Policy, then **Create**.
3. In the left menu, open **Audience**:
   - Leave **Publishing status** on **Testing**. Don't press "Publish app": in Testing, only
     the accounts listed as test users can sign in, which is what this app wants.
   - Under **Test users**, click **Add users** and add your Gmail address and your
     friends' addresses (up to 100), then **Save**.
4. **Data Access** needs nothing. The app only asks for `openid` and `email`, which
   Google always allows without review.
5. In the left menu, open **Clients** → **Create client**:
   - Application type: **Web application**. Name: anything, e.g. `Riftdex local`.
   - **Authorized JavaScript origins:** leave empty (the app signs in from the server, not from JavaScript).
   - **Authorized redirect URIs** → **Add URI**: `http://localhost:8000/auth/google`.
     Add your HTTPS tunnel address too if you use one (see below). It must match exactly,
     with no `/` at the end.
   - Click **Create**.
6. **Copy the Client secret now.** Google shows it (and offers **Download JSON**) only in
   the dialog that opens after Create. Afterwards the console only shows its last four
   characters. If you lose it, open the client, click **Add secret**, put the new one in
   `.env`, then **Disable** and delete the old one.
7. Put the **Client ID** and **Client secret** in `.env` in the project folder (if it
   doesn't exist yet, make it with `cp .env.example .env`):

   ```bash
   GOOGLE_CLIENT_ID=1234567890-abc123.apps.googleusercontent.com   # the ID ends like this
   GOOGLE_CLIENT_SECRET=GOCSPX-...
   ```

   `web` checks them when it starts: a missing value, swapped values, an ID that doesn't
   end in `.apps.googleusercontent.com`, or a stray space stops it with a suggested fix.
   It also prints the exact redirect URI that must be in step 5's list.

   `.env` is gitignored. Never commit it: the client secret proves that a sign-in
   request really comes from this app. A new client can take a few minutes to work;
   if Google says `redirect_uri_mismatch` or `invalid_client` straight away, wait 5 minutes and try again.

8. Let your Google account take over the existing collection of `me` (made by the
   command line), instead of starting a new, empty user:

   ```bash
   uv run riftbound-card-db user email me you@gmail.com
   ```

9. Start the app and open <http://localhost:8000>:

   ```bash
   uv run riftbound-card-db web
   ```

### Privacy and terms links

In Google Auth Platform → **Branding** → **App domain**, enter your public HTTPS
address followed by `/privacy` for the privacy policy and `/terms` for the terms
of service. Both pages open without signing in. For a local preview, open
<http://localhost:8000/privacy> and <http://localhost:8000/terms>.

### If signing in fails

| Google says | Cause and fix |
|---|---|
| **Error 403: access_denied** / "has not completed the Google verification process" | That account isn't a test user. Add it under Google Auth Platform → **Audience → Test users**. |
| **Error 400: redirect_uri_mismatch** | The address the app sent isn't in the client's **Authorized redirect URIs**. It must be exactly `PUBLIC_URL/auth/google` (check `http` vs `https`, the port, and no trailing `/`). Changes can take a few minutes. |
| **Error 401: invalid_client** | The Client ID or secret in `.env` is wrong or was disabled. Copy the ID again; if the secret is lost, add a new one (step 6). |
| The app says the keys are missing, swapped, or not a client ID | `.env` isn't in the project folder, a value is empty, or it was pasted wrongly: copy both values again (step 5). |
| The app says the sign-in "came back to a different address" | You opened the app at another address than `PUBLIC_URL` (e.g. `127.0.0.1` instead of `localhost`). Browsers keep the sign-in cookie per address: open exactly `PUBLIC_URL`. |

## How a Google account becomes a user

`collection/db.py::user_for_google_account` decides, the first time an account signs in:

1. An account that signed in before is found by its Google id, so changing the email later doesn't matter.
2. If a user was given this email with `user email` and isn't linked yet, the account takes over that user.
   This only happens if Google says the email is **verified**; otherwise anyone could claim a user by typing an address.
3. Otherwise it depends on `OPEN_SIGNUP` in `.env`:
   - **`false` (the default): invite-only.** The sign-in page says the account hasn't been invited, and no user is made.
     To invite someone, choose their name and link their Gmail:
     `uv run riftbound-card-db user add sam`, then `uv run riftbound-card-db user email sam sam@gmail.com`.
     This also keeps emails private: other players only see the name you chose.
   - `true`: a new user is created, named after the part of the email before the `@` (e.g. `pw192764`).
     Other players see that name when sharing and trading.

   The name is what `--user` and sharing use on the command line.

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
client's **Authorized redirect URIs** (Google Auth Platform → Clients → your client), and restart the app. With an `https://` address the
session cookie is also marked `Secure`, so it is never sent unencrypted.

Anyone who can reach the tunnel address sees the sign-in page. Only your Google test users
can get past Google, and with `OPEN_SIGNUP=false` only invited accounts get into the app.

Never leave a tunnel on while running `web --no-login`. The app refuses every test-mode
request that came through a tunnel (the address isn't localhost, or it carries
`X-Forwarded-For` / `Tailscale-Funnel-Request` …), so visitors only get an error page, but
turn the tunnel off anyway: `tailscale funnel --https=443 off`.

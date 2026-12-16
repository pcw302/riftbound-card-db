# Hosting plan (free options only)

Written 2026-11-28. Prices were checked on that date and change often (Hetzner raised prices twice in 2026, Oracle may have cut its free tier, Fly raised RAM prices on 2026-10-01). Check them again before choosing.

## What the app needs from a host

These come from the code as it is now, not from guesses:

| Need | Why | Rules out |
|---|---|---|
| **≥ 2 GB RAM, 4 GB is better** | Loading `ModelScanner` (CLIP + YOLO + RapidOCR) measured **1.56 GB peak RSS** on 2026-11-28, and a scan needs more on top. | Free tiers with 512 MB–1 GB (Render free, Fly's small sizes, PythonAnywhere) |
| **A real disk that persists** | `collection.db`, `prices.db`, `catalog.db`, `data/images/` (74 MB), pending scans and imports, admin jobs. SQLite needs a normal local file system. | Serverless / scale-to-zero hosts with temporary disks (Cloud Run, Vercel, Render free, Heroku-style dynos) |
| **One long-running process** | The models load once at start-up (about 4 s). One scan runs at a time under a lock. Admin jobs start a runner in the background and use file locks. | Platforms that run several copies or put the app to sleep |
| **Linux** | Admin jobs check `/proc/<pid>/cmdline` (`admin/jobs.py`). | Windows hosts (fine on any Linux VM) |
| **HTTPS on a real address** | Google only redirects to `https://` or localhost, and `--no-login` refuses any host other than localhost. Hosting therefore **needs Google sign-in set up first** (`docs/google-login.md`), with `PUBLIC_URL` set to the public address. | — |
| **Disk ≈ 5 GB** | `.venv` is 1.6 GB (CPU torch), data about 100 MB, plus OS and room to grow. | — |
| CPU | Scans take about 0.3 s per card for text reading. Any 2 vCPU machine works. Retraining the detector takes about 2 h on CPU, so do that on a laptop, not the server. | — |

So the right shape is **one small Linux VM with 2–4 GB RAM and a disk**, running `uv run riftbound-card-db web` behind an HTTPS reverse proxy. A VM is also the easiest setup to explain for the course: it is the same commands as on our laptops.

## Decision (2026-11-28)

**Option A with Tailscale Funnel, running inside WSL** on the same Ubuntu 24.04 where the app runs (systemd is already on in `/etc/wsl.conf`). Funnel gives a fixed `https://<machine>.<tailnet>.ts.net` address for free, which Google sign-in needs. The code needs no changes for it (checked through the real Funnel, see below): the Google return address comes from `PUBLIC_URL` (`web/routes/auth.py`), `deps.same_origin` accepts `PUBLIC_URL`'s origin, and the cookie becomes HTTPS-only for an `https://` `PUBLIC_URL` (`web/app.py`).

**Set up so far (2026-11-28):** Tailscale 1.104.7 in WSL (a systemd service, starts with WSL), machine `riftdex`, tailnet `tailfeaf7c`, HTTPS certificates on, and Funnel on with `tailscale funnel --bg 8000`. The address is **`https://riftdex.tailfeaf7c.ts.net`**, which was reached from the internet with a test server. Next: Google sign-in (step 4).

**Moved to the desktop PC (2026-11-30):** the laptop ran `backup`, `tailscale funnel reset` and `sudo tailscale logout` (freeing the name `riftdex`); the desktop PC installed Tailscale (steps 1 and 3, same account, hostname `riftdex`), took the laptop's `collection.db` from the backup, and copied the laptop's `.env` (Google keys, `PUBLIC_URL`, `OPEN_SIGNUP=true`). Because the name stayed `riftdex`, the address and Google's redirect URI didn't change. To move it again, do the same: only one machine can hold the name and the collections.

Still to decide (suggestions in brackets):
- Who can sign in: the app is now invite-only by default (see below). Google's consent screen can also stay in **Testing** mode, which limits sign-in to listed test users. [both]
- When it's up: started by hand for demos, or always on as systemd services with Windows sleep off. [by hand first]
- Which computer hosts it: only one can, because `data/collection.db` is per machine. [decided: the desktop PC `PW-PC-2020`, since 2026-11-30]
- The machine and tailnet names, which become the address. Pick them once: changing them means editing `.env` and Google's redirect URI again.

## Setting it up (Tailscale Funnel on WSL)

Do these in WSL. The `sudo` steps need your password, so run them yourself.

1. **Install Tailscale and sign in.** Create a free Tailscale account when it asks.
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   sudo tailscale up                          # prints a login link: open it in the browser
   sudo tailscale set --operator=$USER        # so later tailscale commands don't need sudo
   sudo tailscale set --hostname=riftdex      # the first part of the address (pick your own)
   ```
2. **Pick the tailnet name** (the second part of the address): Tailscale admin console → DNS → *Tailnet name*. You can re-roll the generated name until you like one. On the same page, make sure **MagicDNS** and **HTTPS certificates** are on.
3. **Turn on Funnel and point it at the app.** The first time, `tailscale funnel` prints a link that lets this machine use Funnel: open it and approve.
   ```bash
   tailscale funnel --bg 8000                 # https://riftdex.<tailnet>.ts.net -> http://127.0.0.1:8000
   tailscale funnel status                    # shows the public address
   ```
   `--bg` keeps the setting after a restart of Tailscale or WSL, until `tailscale funnel reset`. A new Funnel address can take up to about 10 minutes to resolve on the internet.
4. **Set up Google sign-in** (`docs/google-login.md`), using the Funnel address:
   - `.env`: `PUBLIC_URL=https://riftdex.<tailnet>.ts.net`, no trailing `/`.
   - Google console → Clients → your client → Authorized redirect URIs: add `https://riftdex.<tailnet>.ts.net/auth/google`. Keep the `http://localhost:8000/auth/google` one too.
   - Consent screen in Testing mode: add your partner's and your Gmail addresses as test users.
5. **Keep your collection and admin rights:**
   ```bash
   uv run riftbound-card-db user email me <your gmail>     # your Google account signs in as `me`
   uv run riftbound-card-db user admin me                  # if `user list` doesn't already show admin
   ```
6. **Start the app without test mode** (keep the default `--host 127.0.0.1`: Funnel connects locally, so nothing else needs to reach the port):
   ```bash
   uv run riftbound-card-db web
   ```
   It prints the redirect URI it expects: check that it matches what you added in Google.
7. **Test from a phone on mobile data** (not your Wi-Fi), so it really goes through the internet: open the address, check the page has its dark styling, sign in, scan a photo, and open `/trades`.

To stop serving the site publicly: `systemctl --user stop riftdex` (or Ctrl+C a terminal copy), then `tailscale funnel reset`. Visitors then get an error instead of the sign-in page.

### Keeping it running (set up 2026-11-30)

The files are in `deploy/`; both use this machine's paths (`/home/pw1927`, the Windows user `pw192`), so edit them on another host.

- **The app is a systemd user service** (`deploy/riftdex.service`): it starts with WSL, restarts 5 s after a crash, and stops retrying after 5 failures in 2 minutes (a bad `.env`), so `systemctl --user status riftdex` shows the error. Only the app is stopped on restart (`KillMode=process`), so a running admin job keeps going.
  ```bash
  cp deploy/riftdex.service ~/.config/systemd/user/ && systemctl --user daemon-reload
  systemctl --user enable --now riftdex
  sudo loginctl enable-linger $USER          # once: start at boot without anyone logging in
  systemctl --user restart riftdex           # after any code change
  journalctl --user -u riftdex -f            # its output
  ```
  Don't also start `web` in a terminal: port 8000 can only be used once.
- **Scheduled jobs** (`deploy/riftdex.crontab`, installed with `crontab deploy/riftdex.crontab`): 16:00 `backup --to` OneDrive (`riftdex-backups`, synced off the PC; also copies new scan photos and, while `KEEP_UPLOADS=true`, every uploaded photo), 16:30 `prices`. Output goes to `data/logs/backup.log` and `prices.log`; check them now and then. They only run while WSL is running. Backups are about 100 KB each and are never deleted automatically.
- **Windows starts WSL at sign-in** (2026-12-15): `deploy/riftdex-start.vbs`, copied into the Windows Startup folder (`shell:startup`), starts WSL without a window and keeps it open. Before this, the site stayed down after every PC restart until someone opened WSL. The PC must still be on and signed in, with sleep off. `wsl --shutdown` still stops everything; double-click the file to start it again.

### If something goes wrong

| Symptom | Likely cause |
|---|---|
| `tailscale funnel` says Funnel isn't enabled | Open the link it prints and approve Funnel for this machine, or check that HTTPS certificates are on (step 2). |
| The phone can't find the address | DNS for a new Funnel name is still spreading: wait about 10 minutes. Also check that `tailscale funnel status` lists it. |
| The address hangs **from inside WSL itself** | Inside WSL, MagicDNS resolves the name to this machine's own Tailscale IP, which doesn't answer the Funnel port. Test from a phone or the Windows browser instead, or with `curl --doh-url https://1.1.1.1/dns-query https://riftdex.tailfeaf7c.ts.net/`. |
| `tailscale status` says `offline`, the log shows `map response long-poll timed out` | The daemon got stuck (seen after WSL slept, 2026-11-30): `sudo systemctl restart tailscaled`, then `tailscale funnel --bg 8000` again if `tailscale funnel status` says `No serve config`. |
| A Tailscale error page or 502 | The tunnel works but the app isn't running on port 8000. |
| Google **redirect_uri_mismatch** | The redirect URI in Google isn't exactly `PUBLIC_URL/auth/google` (see `docs/google-login.md`). |
| "came back to a different address" | You opened `localhost` while `PUBLIC_URL` is the Funnel address, or the other way round. Use the Funnel address. |

## Options considered

### Free options

Only plans that cost nothing. "Free forever" means it stays free while we stay inside its limits. "Free credit" means a cloud account's starting balance pays for a normal server until the credit or its time runs out (enough for a semester, not for good).

| Option | Kind | RAM | Fits? | Notes |
|---|---|---|---|---|
| **A. Cloudflare Tunnel from our own computer** | free forever | the laptop's (15 GB) | ✅ | No server. `cloudflared` gives a public `https://` address that points at `localhost:8000`. The site is only up while the laptop is on and awake. A *named* tunnel keeps the address stable, which Google sign-in needs; that needs a domain on Cloudflare (a bought one, about $10/year). A free `trycloudflare.com` quick tunnel changes address every time. Tailscale Funnel is the same idea and gives a fixed `*.ts.net` address for free. |
| **B. Oracle Cloud Always Free (Ampere A1, ARM)** | free forever | 12 GB (24 GB before the reported cut) | ✅ if you get one | The only free-forever server with enough RAM. Reports say the allowance was halved to 2 OCPU / 12 GB on 2026-06-15, which is still plenty. Free ARM capacity is often "out of capacity" in popular regions (keep retrying, or pick another home region; the home region can't be changed later). Idle free instances can be reclaimed. Sign-up needs a card (it isn't charged). It's ARM, so first check that `uv sync` installs torch, onnxruntime and ultralytics. |
| **C. AWS Free plan** (`t4g.small`, ARM, 2 GB) | free credit: $100–200, 6–12 months (AWS's pages disagree) | 2 GB | ⚠️ tight | `t4g.small` is on the free-plan list for accounts made after 2025-07-15. 2 GB is just enough for the 1.56 GB peak if we add a 2 GB swap file. Larger free-plan types (`m7i-flex.large`, 8 GB) burn credit faster. Needs a card. Stopped instances still pay for disk. |
| **D. Azure for Students** | free credit: $100, no card | 4 GB with a B2s-class VM | ✅ for a few months | Needs a school email and no card. The always-free student VMs (B1s, B2pts v2, B2ats v2) only have 1 GB, which is too small, so a 4 GB VM spends the $100. That's roughly 3 months, so check it in Azure's price calculator. When the credit is gone, the subscription is disabled (nothing is charged). |

Ruled out even though they're free:

| Option | Why not |
|---|---|
| Hugging Face Spaces (free CPU, 16 GB) | The disk is wiped on every restart, so collections would be lost. |
| Render / Koyeb / Fly free sizes | 512 MB–1 GB of RAM; the models need 1.6 GB. Render's free tier also sleeps and has no persistent disk. |
| Google Cloud free `e2-micro` | 1 GB of RAM. (The $300 trial lasts 90 days, which is shorter than D.) |
| Vercel, Netlify, Cloud Run | No persistent disk for SQLite, and every cold start reloads the models. |
| GitHub Student Pack DigitalOcean credit | Reported ended (last day to redeem 2026-07-31). Check education.github.com/pack in case it's back. |

### Recommendation (before the decision)

1. **Start with A, a Tunnel from the main computer.** It costs nothing, takes about 15 minutes, needs no code changes, and the data stays where it already is. That covers demos and grading. Use Tailscale Funnel for a fixed free address, or Cloudflare if we buy a domain.
2. **If the site must stay up when the laptop is off: B, Oracle Always Free.** It's the only option that is free for good and has enough RAM. Try to create the A1 instance early, since capacity can take days to get.
3. **If Oracle has no capacity: D, Azure for Students** (no card needed) for the months that matter, or **C, AWS** with a swap file. Both run out, so they're a bridge, not a home.

The setup is the same on any server (B, C, D):
- Ubuntu with `uv sync`, then `uv run riftbound-card-db update`.
- A `systemd` service running `riftbound-card-db web --host 127.0.0.1`, which restarts on crash and at boot.
- **Caddy** in front: automatic Let's Encrypt HTTPS, and a two-line config `reverse_proxy localhost:8000`.
- A free subdomain (e.g. DuckDNS) pointing at the server.

## Before opening to the public (checked 2026-11-28)

Done:
- [x] **Test mode can't leak through the tunnel.** `--no-login` refused `--host` other than localhost, but Funnel connects from localhost, so with Funnel on, the internet would have been `me` (an admin). `web/deps.py::check_local_request` now refuses (403) any test-mode request whose address isn't localhost or that carries a proxy header such as `X-Forwarded-For` or `Tailscale-Funnel-Request`.
- [x] **Invite-only sign-in** (`OPEN_SIGNUP=false`, the default). A Google account only gets in once it's linked to a user with `user add NAME` + `user email NAME GMAIL`. This also fixes names: invited users get the name the admin chose, so other players never see part of anyone's email. `OPEN_SIGNUP=true` brings back sign-up for any Google account.
- [x] **Demo users removed** (`demo-users --remove`; only `me` is left).
- [x] **`backup` command:** `uv run riftbound-card-db backup [--to DIR]`.

Still to do:
- [x] Google sign-in keys in `.env` with `PUBLIC_URL=https://riftdex.tailfeaf7c.ts.net` (setup step 4; done 2026-11-30, and `me` is linked to the owner's Gmail).
- [x] **Open sign-up** (2026-11-30, the user's choice): `OPEN_SIGNUP=true`, so any Google account gets a new, empty user named after its email. For Google to let strangers in, the consent screen must also be **published** (Audience → Publish app), not in Testing.
- [ ] Invite your partner: `user add NAME`, then `user email NAME their@gmail.com`. Link your own Gmail: `user email me <your gmail>`.
- [x] **Card pictures from Riot's CDN** (2026-12-02, `IMAGES_FROM_RIOT=true`, the default; `web/pictures.py`): browsers load card pictures, already resized, from Riot's image CDN, so the home upload line no longer sends them (only RiftHunt's 21). `IMAGES_FROM_RIOT=false` in `.env` and a restart serves them from this PC again.
- [x] Copy a backup off the computer: daily at 16:00 to OneDrive by cron (2026-11-30, see Keeping it running).

Fine to leave for a class project: no rate limits (one scan runs at a time, and only invited people get in), uploads over 25 MB are refused only after they arrive, no access log, and the site is up only while Windows is awake.

## Other work once it's hosted

- **No code changes are needed for the tunnel** (checked 2026-11-28 through the real Funnel). Tailscale forwards `Host`, `X-Forwarded-Proto: https` and `X-Forwarded-For`. Uvicorn (0.54) trusts forwarded headers from `127.0.0.1,::1` by default, and that's where Funnel connects from. So the app sees `https://riftdex.tailfeaf7c.ts.net`, and `url_for` links (stylesheets, trade forms) come out `https://`. The Google return address and the cross-site check use `PUBLIC_URL` anyway.
- **Backups of `data/collection.db`:** it is never rebuilt and holds everyone's collections. Run `uv run riftbound-card-db backup --to <folder off this machine>` now and then.
- **Prices:** run `uv run riftbound-card-db prices` (or `update`) every few days to keep TCGplayer prices current.
- **`--no-login` stays** (2026-12-15): the README's Quickstart uses it so anyone can try the app without Google keys. It only answers on this computer (see above).

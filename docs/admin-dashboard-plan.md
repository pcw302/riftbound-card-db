# Admin dashboard plan

Status: **built 2026-11-17.**

## Why

The course requires that the project can (1) retrain its models on new data, (2) show
validation statistics, and (3) regenerate its figures when the data changes. Today all
three exist only partly, and only on the command line: `train-*` and `evaluate*` print
text, `evaluate` saves JSON, and no figure is drawn from data (`docs/diagrams/` are
hand-made pipeline slides). The admin dashboard (`/admin`) puts all three in the web app.

"New data" means **both** (decided with the user):

- **A new set** in the Riftcodex API (Radiance (RAD) is next; checked 2026-11-17: still
  not listed, 8 sets / 1,451 raw cards). `update` adds its cards; retraining covers them.
- **Scanned photos.** Each saved scan keeps the photo (`data/scans/`), each card's
  `corners`, the app's guess (`predicted_id`) and the user's choice (`chosen_id`).

## Goals

- An admin can see: real-world accuracy from scans, the latest simulated benchmark, the
  real-photo benchmark, the last training reports, and what data the models were built on.
- An admin can start, from the browser: catalog update, identifier retraining (optionally
  with scan crops), detector retraining, benchmarks, and figure regeneration.
- A retrained model is **never installed automatically**. The dashboard compares old vs
  new on real photos and offers Install only when there is no loss (the existing rule
  in CLAUDE.md).
- Figures are PNG files, redrawn from saved results, reproducible, usable on slides.

## Non-goals

- Training the **card detector on scans** (see "The detector limit" below).
- A "mark a missed card" tool on the review page (the thing that would lift that limit).
- Several admins editing the same job at once, job queues, GPU support, email alerts.

## Anti-goals (failure even if it works)

- Scanning becomes slow or breaks while a job runs.
- A model gets replaced without an old-vs-new comparison someone looked at.
- Non-admins can see that `/admin` exists.
- Silent failure: a job that crashes must show its error and suggested fix, like the CLI.

## The detector limit

The detector learns from photos where **every** card is outlined. A scan only records
the cards the detector already found; a missed card is recorded nowhere. Training on scans
would teach it that missed cards are "table": it would get worse at exactly the cards it
already misses (borderless full-art on similar tables). The identification layer does not
have this problem: it only answers "which card is this crop?", and every confirmed scan
card is a correct real example. So scans feed **identifier training** and **statistics**,
never detector training.

## Approaches considered

- **A. Jobs as separate processes (chosen).** A button starts the existing CLI command as
  a child process; output goes to `data/admin_jobs/<id>/log.txt`; the page shows status
  and log. The web server and scans stay responsive, and a job survives page reloads.
- B. Run jobs in a thread inside the web server: less code, but a 2 h CPU job slows every
  scan and dies with the server.
- C. Dashboard only displays results; training stays CLI-only: simplest, but doesn't meet
  "retrain from the dashboard".

## Design

### Who is an admin

- Migration v6: `ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0`
  (appended to `MIGRATIONS`, never editing old steps).
- CLI: `user admin NAME [--remove]`. `user list` shows who is admin.
- Web: a `AdminUser` dependency in `deps.py` (like `SignedIn`) that answers **404** (not
  403) for non-admins, so the page's existence isn't revealed. The nav shows "Admin"
  only to admins. Works the same in `--no-login` test mode (the test user must be admin).

### Jobs (`web/admin_jobs.py`)

- A job is a folder `data/admin_jobs/<id>/` (`paths.admin_jobs`) with `job.json`
  (kind, arguments, who started it, started/finished times, exit code, result files) and
  `log.txt` (the child's stdout+stderr). A folder, like pending scans, so it survives
  restarts.
- Started with `subprocess.Popen([sys.executable, "-m", "riftbound_card_db.cli", ...])`
  at lower priority (`os.nice`), so scans win the CPU. Output is unbuffered (`-u`).
- **One job at a time.** Starting a second one is refused with a message naming the one
  running. Running = `job.json` has no exit code and its pid is alive; a dead pid without
  an exit code is shown as "stopped (server restarted?)".
- A Stop button sends SIGTERM.
- The page shows the last ~200 log lines and refreshes itself every few seconds while a
  job runs (a `<meta http-equiv="refresh">`, no JavaScript needed).
- Kinds: `update`, `train-identifier [--with-scans]`, `train-detector`, `evaluate`,
  `evaluate-real`, `figures`. Each maps to a fixed CLI argument list; nothing from the
  form is passed through as free text.

### Candidate models and the install gate

- Training already saves to `data/identifier_runs/` / `data/detector_runs/` without
  installing. The dashboard calls a finished run a **candidate**.
- `evaluate-real` gets `--head PATH` and `--detector-weights PATH` so it can score a
  candidate without installing it, and **saves its results** as JSON in
  `data/benchmarks/real/` (it only prints today).
- After a training job, the dashboard automatically runs `evaluate-real` twice (installed,
  candidate) as one comparison job and shows a side-by-side table. The validation set is
  `data/real_photos/` **plus held-out scans** (below), because 2 photos / 9 cards alone is
  too small to judge. More real photos are coming (week of 2026-11-17); add them to
  `data/real_photos/labels.json` and the gate gets stronger with no code change.
- **Install** appears only when the candidate is not worse on names right and cards found
  (and, added during the build, has no more false finds: see below).
  Installing copies the file (`install_head` / `install_detector`) and reloads the
  web app's `ModelScanner` in place under its existing lock, so no restart is needed.
- The commit rule still applies: installing on one machine doesn't commit the model. The
  page reminds the admin to commit `models/...` with the comparison in the message.

### Scans as training and validation data

- `collection/scan_data.py`: list confirmed scan cards (`chosen_id IS NOT NULL`), re-cut
  each crop from the stored photo with `corners` + `flatten`.
- Split **by scan**, seeded: 20% of scans are validation only, never training (cards
  from one photo share lighting, so splitting by card would leak).
- `train-identifier --with-scans` adds the training-scan crops to the simulated photos.
  Real crops are few, so each is repeated (weight to be chosen and commented by the
  builder; start with matching ~10% of the training examples).
- Labels are trusted as the user's choice. Known weakness: a wrong guess the user
  accepted without checking becomes a wrong label. Stated on the dashboard.

### Statistics shown

1. **Real-world, from scans** (computed on page load, like key cards, never stored):
   scans and cards, share where the first guess was kept (`predicted_id = chosen_id`),
   share skipped, by week.
2. **Simulated benchmark**: newest `data/benchmarks/*.json` (top-1, top-3, same-name,
   detection recall, false detections, time), with its date and seed.
3. **Real photos**: newest `data/benchmarks/real/*.json`.
4. **Training**: newest identifier `report.json` (before/after) and the detector's
   `results.csv` (written by Ultralytics even with `plots=False`).
5. **Data**: catalog sets and card count, newest raw download time, whether the index
   matches the catalog, whether Riftcodex has sets the catalog doesn't (only checked when
   the admin presses "Check for new sets", never on page load).

### Figures (`analysis/figures.py`, matplotlib, `uv add matplotlib`)

Written to `data/figures/*.png` (gitignored) by `uv run riftbound-card-db figures` and by
the dashboard button; also redrawn automatically at the end of `evaluate`,
`evaluate-real` and training jobs. Each reads only saved files, so the same inputs give
the same PNGs (fixed size, dpi, `svg.hashsalt`/no timestamps in metadata).

1. Benchmark accuracy over time (top-1, top-3, same-name per saved run).
2. Confirm-threshold trade-off (from the newest run's `threshold_table`), with the
   threshold in use marked.
3. Real-world first-guess accuracy by week (from scans).
4. Identifier before/after (trained, held-out, tough held-out).
5. Detector training curve (mAP per epoch from `results.csv`).
6. Candidate vs installed on real photos (when a comparison exists).

Colours follow `design/tokens.css` (dark background) so they fit the app and slides.
A missing input skips that figure with a note on the page, not an error.

### Page

`/admin` (`routes/admin.py`, `templates/admin.html`, matching the design mockup):
Status strip (data, models, running job) → Statistics → Figures grid → Actions (buttons,
each with its expected duration) → Job log → Candidate comparison + Install.

## Constraints

- uv only; type hints everywhere; `mypy` clean; tests never touch the network or real
  models (jobs tested with a fake command, e.g. `python -c`; figures tested on small JSON
  fixtures; `--with-scans` tested with `HalvesEmbedder`).
- Heavy imports stay inside commands; the dashboard page itself must not import torch.
- Every failure is a `PipelineError(message, fix)`; a failed job shows its last error
  lines and exit code.
- CLAUDE.md, README status/roadmap and `docs/database-schema.md` updated in the same
  commits.

## Left to the builder

Exact page layout within the design system, log refresh interval, scan-crop weighting
(commented), how `figures` styles axes, test structure.

## Changes during the build

- "Cards found" counted things that aren't cards (on the real photos: 11 found for 9
  cards), so a detector that found more junk passed as no loss. Found is now capped at each
  photo's own card count and the extra are a "False finds" row where fewer is better.
- Figures (2026-11-17, after trying the dashboard): the six planned figures said little, so
  there are two: accuracy over time (real photos with counts, held-out scans, simulated top-1,
  and where the models in use changed) and the new model vs the one in use (counts, difference
  per row and the install verdict). The list under "Figures" above is the original plan.
- The modules live in one package, `admin/` (`jobs.py`, `runner.py`, `stats.py`,
  `scan_data.py`, `compare.py`, `figures.py`), not `web/admin_jobs.py`,
  `collection/scan_data.py` and `analysis/figures.py` as planned above: they are shared by
  the web page and the CLI, and keeping them together keeps torch out of the page.
- The scan split is per **photo**, by a seeded hash of the stored photo's file name, so a
  photo stays on the same side (training or held-out) as more scans are added. By photo,
  not by scan id: photos are stored by sha256, so scanning one photo twice gives two scans
  of one file, which must not land on both sides.
- Scans of the labelled real photos (`data/real_photos/labels.json`, matched by sha256) are
  left out of both halves: those photos are the test set. The admin page says not to scan
  them in the app.
- Install refuses a stale comparison (the models in use changed since it was measured),
  a running job, a job that is not a finished training job, a candidate file whose sha256
  no longer matches the one measured (trained again since), runs that measured different
  photos or scans (different totals), and runs that measured nothing (every row 0/0).
  The page hides Install once that model is installed, or when the models in use changed.
- Install copies to a temporary file next to the destination, checks its sha256, then
  renames it into place, so the app never sees half a file.
- A figure whose input is missing or damaged is skipped on its own, and the page shows the
  reason (`skipped: ...`) instead of an error.
- The job runner checks that a job is alive by reading `/proc`, so jobs need Linux or WSL.
- Every admin POST checks where the request came from (`web/deps.py::same_origin`): a
  `Sec-Fetch-Site: cross-site` or an `Origin` other than the app's own (or `PUBLIC_URL`'s)
  is refused with 403. In `--no-login` mode nobody signs in, so the SameSite cookie can't
  stop another site's page from posting as the (admin) test user.
- Users and uploads page (2026-11-30, asked for once the friends test group started): `/admin/users`, linked from the top of `/admin`, read-only. A table of users (`db.user_summaries`: email, admin, joined, copies, different cards, saved scans, kept uploads, last active; totals only, never which cards) and the kept uploads (`admin/uploads.py`, `KEEP_UPLOADS=true`): thumbnails newest first, who and when, cards found or the scanner's error, and "saved" when the photo was saved as a scan (`db.saved_photo_files`, matched by sha256). `?uploader=<id>` shows one user's. Thumbnails are made once into `data/upload_thumbs/`, outside the upload folders, which stay as written; the full photo opens at `/admin/uploads/<folder>/photo` (folder names must match `FOLDER_NAME`, so nothing outside `data/uploads/` can be reached). A separate page, so `/admin`'s 5 s reload during jobs doesn't reload photos.

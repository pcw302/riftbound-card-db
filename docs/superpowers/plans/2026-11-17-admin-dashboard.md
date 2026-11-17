# Admin Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An admin-only `/admin` page that shows validation statistics and figures, and retrains the models on new data (new sets, confirmed scans) as background jobs with a no-loss install check.

**Architecture:** A new `riftbound_card_db/admin/` package holds everything the CLI and web share: statistics readers, figures, scan data, the job runner and the install comparison. Jobs are child processes (`python -m riftbound_card_db.admin.runner <job dir>`) that run fixed CLI command lists and record their own exit code, so the web server only starts, reads and stops them. `web/routes/admin.py` is the page.

**Tech Stack:** Python 3.12, FastAPI + Jinja2, SQLite, NumPy/PyTorch (existing), matplotlib (new, Agg backend), pytest, mypy.

**Spec:** `docs/admin-dashboard-plan.md` (read it first; this plan argues from it).

## Global Constraints

- uv only: `uv add matplotlib`; no pip, no `requirements.txt`.
- Type hints on every function, tests included; `uv run mypy` clean (`disallow_untyped_defs`). `X | None`, `Path`, `JsonObject` + `files.read_json_object()` for project JSON.
- Every failure raises `PipelineError(message, fix)`; never a bare traceback or silent skip.
- Paths only via `paths.DataPaths` (add new ones there); never `data_dir / "x"` in commands or routes.
- Heavy imports (torch, open_clip, ultralytics, matplotlib) only inside the functions that need them; `/admin` must render without importing torch.
- Schema change = append to `db.MIGRATIONS`; never edit an existing step.
- Tests: no network, no real CLIP/YOLO; use `HalvesEmbedder`, `fake_card`, `httpx.MockTransport`, `tests/web_helpers.py`. Test modules never import each other.
- A model is never installed without a finished comparison showing no loss.
- New pages match `design/` (dark theme, `tokens.css`); additions go in `web/static/web.css`.
- Each task ends with `uv run pytest` and `uv run mypy` passing, then a small commit whose message says why, ending with the Co-Authored-By line.
- Update `CLAUDE.md` / `docs/database-schema.md` / `docs/code-guide.md` in the same commit as the change that makes them wrong.

## Review Focus

1. **Two starts at once** (double-click, two tabs): the second is refused with a message naming the running job; never two training processes. → Task 6 test `test_second_job_is_refused`.
2. **Server restarted mid-job:** the runner keeps going on its own; if the runner itself died, the job shows "stopped" instead of "running" forever. → Task 6 test `test_dead_runner_shows_stopped`.
3. **Install without a valid comparison** (failed job, stale form, crafted POST): refused with 400 and a fix. → Task 7 test `test_install_refused_without_passing_comparison`.
4. **Fresh machine** (no benchmarks, scans, runs, figures): `/admin` renders "not run yet" for every section, status 200. → Task 2 test `test_admin_page_with_no_data`.
5. **Scan whose photo file is gone** (data copied between machines): skipped and counted in the output ("skipped 1 scan card: photo missing"), never a crash. → Task 4 test `test_missing_photo_is_counted`.

---

### Task 1: Admin flag (schema v6, db functions, CLI)

**Files:**
- Modify: `src/riftbound_card_db/collection/db.py` (add `SCHEMA_V6`, append to `MIGRATIONS`, new functions after `users_with_emails`)
- Modify: `src/riftbound_card_db/cli/__init__.py:137-140` (`user` choices + `--remove`), `src/riftbound_card_db/cli/collection.py::cmd_user`
- Modify: `docs/database-schema.md`, `CLAUDE.md` (schema version 6, `user admin`)
- Test: `tests/test_collection_db.py`, `tests/test_cli.py`

**Interfaces:**
- Produces: `db.is_admin(con, user_id: int) -> bool`, `db.set_admin(con, name: str, admin: bool) -> None` (unknown name → `PipelineError` via `user_id`), `db.users_with_emails` unchanged; new `db.admin_names(con) -> list[str]`.

- [ ] **Step 1: Write failing tests**

```python
def test_admin_flag(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "c.db")
    me = db.user_id(con, "me")
    assert not db.is_admin(con, me)
    db.set_admin(con, "me", True)
    assert db.is_admin(con, me) and db.admin_names(con) == ["me"]
    db.set_admin(con, "me", False)
    assert not db.is_admin(con, me)

def test_v5_database_upgrades_to_v6(tmp_path: Path) -> None:
    # build a v5 file by running MIGRATIONS[:5] by hand, then db.connect: user_version == 6, is_admin false

# tests/test_cli.py
def test_user_admin(tmp_path, capsys) -> None:
    # main(["--data-dir", ..., "user", "admin", "me"]) == 0; "user list" prints "me  (admin)";
    # "user admin me --remove" clears it; "user admin nobody" returns 1 with the add-user fix
```

- [ ] **Step 2:** `uv run pytest tests/test_collection_db.py tests/test_cli.py -k admin` → FAIL.
- [ ] **Step 3: Implement.** `SCHEMA_V6 = "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0;"` with comment `# 5 -> 6: users.is_admin, for the admin dashboard`. CLI: `choices=["list", "add", "email", "admin"]`, `p.add_argument("--remove", action="store_true", help="with admin: take admin away")`. `user list` appends `  (admin)` after the name/email.
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 5: Commit** "Add an admin flag to users (schema v6) and `user admin`".

---

### Task 2: `/admin` page, admin-only, with statistics

**Files:**
- Create: `src/riftbound_card_db/admin/__init__.py` (docstring only), `src/riftbound_card_db/admin/stats.py`
- Create: `src/riftbound_card_db/web/routes/admin.py`, `src/riftbound_card_db/web/templates/admin.html`
- Modify: `src/riftbound_card_db/web/deps.py` (`User` gets `is_admin: bool = False`, set in `find_signed_in_user`; new `AdminUser`), `web/app.py` (include router), `templates/base.html` (nav entry when `user.is_admin`), `templates/icons.html` (an `admin` icon), `web/static/web.css`
- Modify: `src/riftbound_card_db/collection/db.py` (`scan_outcomes`)
- Modify: `src/riftbound_card_db/paths.py` (`benchmarks_real`, `admin_jobs`, `figures`)
- Test: `tests/test_admin_stats.py`, `tests/test_web_admin.py`

**Interfaces:**
- Produces in `db.py`: `ScanOutcome(scanned_at: str, predicted_id: str, chosen_id: str | None)` dataclass; `scan_outcomes(con) -> list[ScanOutcome]` (all users: aggregate admin statistics, documented as the one read without a per-user permission check, and reading `scan_cards`, never `collection_entries`).
- Produces in `paths.DataPaths`: `benchmarks_real = root / "benchmarks" / "real"`, `admin_jobs = root / "admin_jobs"`, `figures = root / "figures"`.
- Produces in `admin/stats.py` (all pure reads, each returns `None` when there's nothing yet):
  - `ScanStats(cards: int, scans: int, first_guess_kept: float, skipped: float, by_week: list[tuple[str, int, float]])`; `scan_stats(outcomes: list[ScanOutcome]) -> ScanStats | None`. `by_week` = (ISO week `"2026-W47"`, cards, first-guess share), oldest first. Skipped cards (`chosen_id is None`) count in `skipped`, not in first-guess share's denominator.
  - `latest_json(folder: Path, pattern: str) -> tuple[Path, JsonObject] | None` (newest by file name; names start with a UTC stamp).
  - `DataStatus(sets: list[tuple[str, str, int]], cards: int, newest_download: str | None, index_matches_catalog: bool)`; `data_status(paths: DataPaths) -> DataStatus | None` (None when `catalog.db` is missing). Index check = manifest `catalog_sha256` equals `index.catalog_sha256(catalog_db)`, no loading of embeddings.
  - `detector_curve(results_csv: Path) -> list[tuple[int, float]] | None` (epoch, `metrics/mAP50-95(B)`).
- Produces in `web/deps.py`: `AdminUser = Annotated[User, Depends(current_admin)]`; `current_admin` raises `NotFound("There is no page here.", "Check the address.")` for non-admins (same text as an unknown page, so nothing leaks).

- [ ] **Step 1: Write failing tests**

```python
# tests/test_admin_stats.py
def test_scan_stats() -> None:
    outcomes = [ScanOutcome("2026-11-16T10:00:00+00:00", "a", "a"),
                ScanOutcome("2026-11-16T10:00:00+00:00", "a", "b"),
                ScanOutcome("2026-11-17T10:00:00+00:00", "c", None)]
    s = scan_stats(outcomes)
    assert s is not None and s.cards == 3 and s.first_guess_kept == 0.5 and s.skipped == pytest.approx(1 / 3)
    assert s.by_week == [("2026-W47", 3, 0.5)]
def test_scan_stats_empty() -> None: assert scan_stats([]) is None
def test_latest_json_picks_newest(tmp_path) -> None: ...  # two stamped files -> the later one
def test_detector_curve(tmp_path) -> None: ...  # a 3-line results.csv with Ultralytics' header -> [(1, x), (2, y)]

# tests/test_web_admin.py  (fixtures like test_web_sharing.py: alex signs in via FakeGoogle)
def test_non_admin_gets_404(alex) -> None: assert alex.get("/admin").status_code == 404
def test_admin_sees_page_and_nav(alex, con) -> None:
    db.set_admin(con, "alex", True); r = alex.get("/admin")
    assert r.status_code == 200 and 'href="/admin"' in r.text
def test_nav_hides_admin_from_others(alex) -> None: assert 'href="/admin"' not in alex.get("/collection").text
def test_admin_page_with_no_data(alex, con) -> None:  # Review Focus 4
    db.set_admin(con, "alex", True); r = alex.get("/admin")
    assert r.status_code == 200 and r.text.count("Not run yet") >= 3
def test_no_login_admin(tmp_path) -> None: ...  # no_login_config user "me", set_admin(me) -> 200
```

- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3: Implement.** Page sections in this order (spec "Page"): status strip (data, models in use: file + mtime of `models/identify_head.npy` and `models/card_detector.pt`, running job placeholder), Statistics (scans; simulated benchmark from `latest_json(paths.benchmarks, "*.json")` showing top1/top3/same_name_top1 and each detector's detection_recall/false_detections/seconds_per_photo; real photos from `latest_json(paths.benchmarks_real, "*.json")`; identifier `report.json` under `paths.identifier_runs/seed0`; detector curve last epoch), Figures (empty grid for now), Actions (empty for now). Missing data renders `Not run yet` plus the CLI command that makes it. Template text for the scan-label caveat: "Scan labels are what people confirmed; a wrong guess accepted without checking counts as right."
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS; also `uv run python -c "import sys, riftbound_card_db.web.routes.admin; assert 'torch' not in sys.modules"`.
- [ ] **Step 5: Commit** "Admin page with validation statistics, admins only".

---

### Task 3: `evaluate-real` saves results and can score a candidate model

**Files:**
- Modify: `src/riftbound_card_db/vision/index.py` (`load_index(catalog_db, index_dir, head_path: Path = HEAD_PATH)`)
- Modify: `src/riftbound_card_db/vision/evaluate_real.py` (`save_real_results`), `cli/__init__.py` (flags), `cli/vision.py::cmd_evaluate_real`
- Test: `tests/test_evaluate_real.py`, `tests/test_index.py`

**Interfaces:**
- Produces: `save_real_results(results: list[PhotoResult], scans: ScanBenchmark | None, models: dict[str, str], out: Path) -> Path` writes `{"models": {...}, "photos": [asdict...], "scans": asdict or null}`; `ScanBenchmark` comes from Task 4 (in this task pass `None`).
- CLI flags on `evaluate-real`: `--head PATH` (default `HEAD_PATH`), `--detector-weights PATH` (default `DETECTOR_PATH`, only with `--detector ai`), `--out PATH` (default `paths.benchmarks_real / f"{UTC stamp}.json"`). `models` records both resolved paths and their sha256.
- A missing `--head`/`--detector-weights` file → `PipelineError` naming the file and "Train one first from the admin page or with `train-identifier`/`train-detector`."

- [ ] **Step 1: Failing tests:** `test_load_index_uses_given_head` (identity head file vs a permuting head file give different `embeddings`), `test_save_real_results_round_trip` (JSON has the three keys and `photos[0]["names_right"]`), `test_missing_head_is_explained` (via `cli.main`, exit 1, message names the path).
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement; `cmd_evaluate_real` passes `AIDetector(args.detector_weights)` and `load_index(..., head_path=args.head)`.
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 5: Commit** "evaluate-real: save results, score candidate models without installing".

---

### Task 4: Scans as data (crops, seeded split, scan benchmark)

**Files:**
- Create: `src/riftbound_card_db/admin/scan_data.py`
- Modify: `src/riftbound_card_db/collection/db.py` (`confirmed_scan_cards`)
- Modify: `cli/vision.py::cmd_evaluate_real` (adds the scan benchmark to the saved JSON and printout)
- Test: `tests/test_scan_data.py`

**Interfaces:**
- Produces in `db.py`: `ScanCardRecord(scan_id: int, position: int, photo_file: str, corners: list[list[float]], chosen_id: str)`; `confirmed_scan_cards(con) -> list[ScanCardRecord]` (`chosen_id IS NOT NULL`, ordered by scan_id, position).
- Produces in `admin/scan_data.py`:
  - `VALIDATION_SHARE = 0.2`, `SPLIT_SEED = 0` (comment: split by scan because cards in one photo share lighting; splitting by card would leak).
  - `ScanCrop(scan_id: int, card_id: str, crop: Image.Image)`.
  - `load_scan_crops(records: list[ScanCardRecord], scans_dir: Path) -> tuple[list[ScanCrop], int]` → (crops, skipped count). Re-cut with `load_photo` + `detect.flatten(np.asarray(photo), np.array(corners, dtype=np.float32))`. A missing photo file is counted in `skipped`, not raised (Review Focus 5); the callers print `skipped N scan card(s): photo missing`.
  - `split_by_scan(crops: list[ScanCrop], share: float = VALIDATION_SHARE, seed: int = SPLIT_SEED) -> tuple[list[ScanCrop], list[ScanCrop]]` → (train, validation). Deterministic: sort distinct scan ids, shuffle with `np.random.default_rng(seed)`, first `ceil(n * share)` are validation (at least 1 when there are ≥ 2 scans, 0 with 1 scan).
  - `ScanBenchmark(cards: int, right: int, skipped: int)`; `run_scan_benchmark(validation: list[ScanCrop], index: Index, embedder: ImageEmbedder) -> ScanBenchmark`: `identify([c.crop ...], index, embedder)`, right when `chosen card_id in` the top entry's `card_ids` (picture only; the crop is already cut, so no detector or OCR, documented).

- [ ] **Step 1: Failing tests** (write a scan with `db.save_scan` on a `fake_card` photo, corners = the card's rectangle):
  - `test_crop_is_recut_from_corners` (crop size == `OUTPUT_SIZE`, mean colour close to the fake card's colour)
  - `test_missing_photo_is_counted` → `([], 1)`
  - `test_split_is_by_scan_and_seeded` (10 scans × 3 cards: validation has whole scans only, 2 scans, same result twice, different with seed 1)
  - `test_run_scan_benchmark` with `HalvesEmbedder` index of the fake colours → `right == cards`
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement; `cmd_evaluate_real` adds the validation half of the split as `scans` in the saved JSON and prints `Held-out scans: right R/N (picture only)`.
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 5: Commit** "Use confirmed scans as validation data, split by scan".

---

### Task 5: `train-identifier --with-scans`

**Files:**
- Modify: `src/riftbound_card_db/vision/train_identifier.py`, `cli/__init__.py` (flag), `cli/vision.py::cmd_train_identifier`
- Test: `tests/test_train_identifier.py`

**Interfaces:**
- Consumes: `load_scan_crops`, `split_by_scan` (Task 4).
- Produces: `scan_photo_vectors(train: list[ScanCrop], index: Index, embedder: ImageEmbedder, simulated_count: int, target_share: float = SCAN_SHARE) -> PhotoVectors`; `SCAN_SHARE = 0.10` (comment: real crops are few; each is repeated until they make about 10% of training examples, so they matter without drowning the simulated cards). Row = the index row whose `card_ids` contains `card_id`; a card not in the index is skipped and counted. `train_identifier(..., scan_crops: list[ScanCrop] | None = None)` concatenates them before `train_head`; `TrainingReport` gains `scan_cards: int` (0 without scans).
- CLI: `--with-scans` uses only the **train** half of `split_by_scan` (the validation half is what `evaluate-real` scores).

- [ ] **Step 1: Failing tests:** `test_scan_vectors_repeat_to_target_share` (3 crops, `simulated_count=270` → 30 rows, every row maps to the right index row, `tough` all False); `test_card_not_in_index_is_skipped`.
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement (embed each crop once, then `np.repeat`).
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 5: Commit** "train-identifier --with-scans: learn from confirmed real crops".

---

### Task 6: Job runner (child processes, one at a time)

**Files:**
- Create: `src/riftbound_card_db/admin/jobs.py`, `src/riftbound_card_db/admin/runner.py`
- Test: `tests/test_admin_jobs.py`

**Interfaces:**
- `JOB_KINDS: dict[str, JobKind]`, `JobKind(label: str, minutes: str, steps: Callable[[DataPaths, Path], list[list[str]]])` (the `Path` is the job's folder). Each step is CLI arguments (after `riftbound-card-db --data-dir <root>`). Kinds and steps:
  - `update`: `[["update"], ["figures"]]`
  - `evaluate`: `[["evaluate"], ["figures"]]`
  - `evaluate-real`: `[["evaluate-real"], ["figures"]]`
  - `train-identifier`: `[["train-identifier"], *COMPARE("identifier"), ["figures"]]`
  - `train-identifier-scans`: same with `"--with-scans"`
  - `train-detector`: `[["train-detector"], *COMPARE("detector"), ["figures"]]`
  - `check-sets`: `[["check-sets"]]`
  - `figures`: `[["figures"]]`
  - `COMPARE(model)` = `evaluate-real --out <job>/installed.json` then `evaluate-real --head|--detector-weights <candidate> --out <job>/candidate.json`; candidate = `paths.identifier_runs / "seed0" / "identify_head.npy"` or `paths.detector_runs / "card_detector" / "weights" / "best.pt"`.
- `Job(id: str, kind: str, started_by: str, started_at: str, pid: int | None, finished_at: str | None, exit_code: int | None, step: int)`, stored as `<paths.admin_jobs>/<id>/job.json`; `id` = UTC stamp `20261117T101500Z`.
- `start_job(paths: DataPaths, kind: str, started_by: str, python: list[str] | None = None) -> Job`: refuses an unknown kind (`PipelineError`) and refuses when `running_job(paths)` is not None (`PipelineError("A job is already running: <label>, started by <name> at <time>.", "Wait for it to finish, or stop it.")`). Spawns `[*python, "-m", "riftbound_card_db.admin.runner", str(job_dir)]` with `start_new_session=True`, `os.nice(10)` via `preexec_fn`, env `PYTHONUNBUFFERED=1`; `python` defaults to `[sys.executable]` (tests pass a fake).
- `runner.main(job_dir)`: for each step, `subprocess.run([sys.executable, "-m", "riftbound_card_db.cli", "--data-dir", root, *step], stdout=log, stderr=STDOUT)`, updates `step`, stops at the first non-zero exit; writes `exit_code` and `finished_at` last. SIGTERM → writes exit code 143 and stops the current child. Needs `src/riftbound_card_db/cli/__main__.py` (`raise SystemExit(main())`).
- `running_job(paths) -> Job | None`; `job_state(job) -> Literal["running", "finished", "failed", "stopped"]` ("stopped" = no exit code and `pid` not alive, checked with `os.kill(pid, 0)`); `latest_jobs(paths, n: int = 10) -> list[Job]`; `read_log(paths, job_id, lines: int = 200) -> str`; `stop_job(paths) -> None` (SIGTERM to the process group).

- [ ] **Step 1: Failing tests** (fake commands: give `JOB_KINDS` a test kind via `monkeypatch.setitem` whose steps are e.g. `["--help"]`, and a fake runner run with `python=[sys.executable]`):
  - `test_job_runs_and_records_exit_code` (poll `job_state` up to 10 s → `finished`; log contains the help text)
  - `test_failing_step_stops_the_job` (step 1 an unknown command → `failed`, step 2 never ran)
  - `test_second_job_is_refused` (Review Focus 1: first job a step that sleeps via a test kind; second `start_job` raises `PipelineError` naming the first)
  - `test_dead_runner_shows_stopped` (Review Focus 2: write a `job.json` with pid 2**22 + 1 and no exit code → `stopped`, and `running_job` is None)
  - `test_stop_job` → state `failed` with exit code 143 within 10 s
  - `test_unknown_kind_is_refused`
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 5: Commit** "Admin jobs: run CLI steps as a separate process, one at a time".

---

### Task 7: Actions, job log, comparison and install on `/admin`

**Files:**
- Create: `src/riftbound_card_db/admin/compare.py`
- Modify: `web/routes/admin.py`, `templates/admin.html`, `web/scanning.py` (`Scanner.reload`), `tests/test_web_scan.py::FakeScanner` (add `reload`)
- Test: `tests/test_admin_compare.py`, `tests/test_web_admin.py`

**Interfaces:**
- `admin/compare.py`: `Comparison(installed: JsonObject, candidate: JsonObject, rows: list[tuple[str, str, str]], no_loss: bool)`; `compare(job_dir: Path) -> Comparison | None` (None when either JSON is missing). Rows: cards found, names right, held-out scans right (when present). `no_loss` = candidate ≥ installed on every row. Pure function, no models.
- `Scanner` protocol gains `reload(self) -> None`; `ModelScanner.reload` re-runs `load_index` and builds a new `AIDetector()` under `self.lock`.
- Routes (all `AdminUser`, so non-admins get 404):
  - `POST /admin/jobs` form `kind` → `start_job(st.paths, kind, user.name)` → 303 `/admin`; `PipelineError` re-renders `/admin` with the message, 400.
  - `POST /admin/jobs/stop` → `stop_job` → 303.
  - `GET /admin` adds: Actions (one button per `JOB_KINDS`, label + expected time, disabled while a job runs), the running/latest job and `read_log`, `<meta http-equiv="refresh" content="5">` only while running, and for the newest finished training job its `compare()` table plus an **Install** form when `no_loss`.
  - `POST /admin/install` form `job_id` → loads that job; refuses (400, `PipelineError`, Review Focus 3) unless its kind is a training kind, its state is `finished`, `compare(job_dir).no_loss` is true, and the candidate file's sha256 equals the one recorded in `candidate.json`'s `models`. Then `install_head` / `install_detector`, `st.scanner.reload()` if a scanner is loaded, 303 to `/admin?installed=<kind>`; the page then reminds: "Commit models/<file> with these numbers in the message (CLAUDE.md)."
- Install must import `install_head`/`install_detector` inside the route function (they live in modules that import torch / ultralytics). If that is a problem, move both functions (pure `shutil.copyfile`) into `admin/compare.py` and have the vision modules re-export them.

- [ ] **Step 1: Failing tests:**
  - `test_compare_no_loss` / `test_compare_loss` (hand-written installed/candidate JSON).
  - `test_start_and_show_job` (monkeypatch `admin.jobs.start_job` to record the call; POST → 303, called with alex).
  - `test_non_admin_cannot_start_jobs` → 404, nothing started.
  - `test_install_refused_without_passing_comparison` (Review Focus 3): no job → 400; job with a losing comparison → 400; candidate file changed after comparison → 400; `models/` untouched (monkeypatch `HEAD_PATH`/`DETECTOR_PATH` to tmp).
  - `test_install_copies_and_reloads` (passing comparison, FakeScanner records `reload` called, head file copied).
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 5: Commit** "Admin page: start jobs, follow the log, install only after a no-loss comparison".

---

### Task 8: Figures (`figures` command, shown on `/admin`)

**Files:**
- Create: `src/riftbound_card_db/admin/figures.py`
- Modify: `pyproject.toml` / `uv.lock` (`uv add matplotlib`), `cli/__init__.py` + a new `cmd_figures` in `cli/vision.py`, `web/routes/admin.py` (`GET /admin/figures/{name}`), `templates/admin.html`
- Test: `tests/test_figures.py`, `tests/test_web_admin.py`

**Interfaces:**
- `FIGURES: dict[str, str]` file name → title, exactly the spec's six: `benchmark-history.png`, `confirm-threshold.png`, `scans-by-week.png`, `identifier-before-after.png`, `detector-training.png`, `candidate-vs-installed.png`.
- `make_figures(paths: DataPaths, con: sqlite3.Connection) -> dict[str, str | None]` → per figure, `None` when written, else the reason it was skipped ("no benchmark run yet"). Writes to `paths.figures` via `.tmp` + `os.replace`. Inputs: `paths.benchmarks/*.json` (all, for history; newest for the threshold table, marking `confirm_threshold` in use), `db.scan_outcomes` → `scan_stats`, identifier `report.json`, `detector_curve`, newest finished training job's `compare()`.
- Reproducibility: `matplotlib.use("Agg")`; fixed `figsize=(8, 4.5)`, `dpi=150`; `savefig(..., metadata={"Software": None})`; colours read once from `web/static/tokens.css` custom properties (`--bg`, `--text`, accent tokens; parse `--name: #hex;`), so figures match the app and slides.
- `GET /admin/figures/{name}`: `AdminUser`; `name` must be a key of `FIGURES` (else `NotFound`); `FileResponse`. Not under `/static`: figures can show scan statistics, so they're admin-only.
- CLI `figures` prints one line per figure: `written` or `skipped: <reason>`.

- [ ] **Step 1: Failing tests:**
  - `test_figures_from_fixtures` (write a small benchmark JSON, a `report.json`, two scans → those figures written, the rest skipped with reasons)
  - `test_figures_are_reproducible` (run twice → identical bytes)
  - `test_unknown_figure_is_404` / `test_figure_needs_admin`
- [ ] **Step 2:** run → FAIL.
- [ ] **Step 3:** Implement; the admin page shows written figures in a grid (each linking to the full PNG) and skipped ones with their reason, plus a "Redraw figures" button (job kind `figures`).
- [ ] **Step 4:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 5: Commit** "Draw validation figures from saved results (figures command, admin page)".

---

### Task 9: `check-sets` (does Riftcodex have sets the catalog doesn't?)

**Files:**
- Modify: `src/riftbound_card_db/catalog/fetch.py` (`api_set_ids`), `cli/catalog.py` (`cmd_check_sets`), `cli/__init__.py`
- Test: `tests/test_fetch.py`, `tests/test_cli.py`

**Interfaces:**
- `api_set_ids(client: httpx.Client) -> dict[str, str]` (set_id → name) using `fetch_all_pages(client, "/sets")`.
- `cmd_check_sets` prints `New in the API: RAD (Radiance). Run `update` (or Update on the admin page) to add them.` or `No new sets: the catalog has all 8.` Compares against `sets.id` in `catalog.db` (check the column name in `catalog/build.py`).
- Only ever run as a command or the admin `check-sets` job, never on page load (spec).

- [ ] **Step 1: Failing tests** with `httpx.MockTransport`: one extra set → named in output; same sets → "No new sets".
- [ ] **Step 2–4:** FAIL → implement → `uv run pytest && uv run mypy` PASS.
- [ ] **Step 5: Commit** "check-sets: say when Riftcodex lists a set the catalog lacks".

---

### Task 10: Docs and a real end-to-end check

**Files:** `CLAUDE.md` (Commands, Architecture: `admin/` package, `/admin`, jobs, figures; Status), `README.md` (Status, commands table, Roadmap step 7), `docs/code-guide.md`, `docs/code-walkthrough.md`, `docs/admin-dashboard-plan.md` (status: built), `.gitignore` (`data/` already covers jobs/figures; confirm).

- [ ] **Step 1:** Update the docs.
- [ ] **Step 2: Manual check** on the real data: `uv run riftbound-card-db user admin me`, `uv run riftbound-card-db web --no-login`, open `/admin`; run **Figures**, **Evaluate real photos**, **Check for new sets** from the page and watch each finish; start **Train identifier** and confirm scans still work while it runs; confirm the comparison appears and that Install only shows when there is no loss. Report what happened, with numbers.
- [ ] **Step 3:** `uv run pytest && uv run mypy` → PASS.
- [ ] **Step 4: Commit** "Document the admin dashboard".

"""The /admin page: admins only, and it renders before anything has been run."""

import json
import os
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from riftbound_card_db.admin import compare, jobs
from riftbound_card_db.collection import db
from riftbound_card_db.collection.scan import ScannedCard
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.vision.evaluate_real import PhotoResult, models_used, save_real_results
from riftbound_card_db.web.app import create_app
from riftbound_card_db.web.config import no_login_config
from web_helpers import LOCAL, FakeGoogle, make_config, sign_in


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "collection.db")


@pytest.fixture
def alex(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> TestClient:
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    return client


def test_non_admin_gets_404(alex: TestClient) -> None:
    r = alex.get("/admin")
    assert r.status_code == 404 and "There is no page here." in r.text


def test_admin_sees_page_and_nav(alex: TestClient, con: sqlite3.Connection) -> None:
    db.set_admin(con, "alex", True)
    r = alex.get("/admin")
    assert r.status_code == 200 and 'href="/admin"' in r.text


def test_nav_hides_admin_from_others(alex: TestClient) -> None:
    assert 'href="/admin"' not in alex.get("/collection").text


def test_admin_page_with_no_data(alex: TestClient, con: sqlite3.Connection) -> None:
    db.set_admin(con, "alex", True)
    r = alex.get("/admin")
    assert r.status_code == 200 and r.text.count("Not run yet") >= 3


def test_a_damaged_catalog_breaks_only_its_own_sections(alex: TestClient, con: sqlite3.Connection, tmp_path: Path) -> None:
    db.set_admin(con, "alex", True)
    DataPaths(tmp_path).catalog_db.write_bytes(b"not a database" * 100)
    r = alex.get("/admin")
    assert r.status_code == 200 and "Actions" in r.text  # the rest of the page, Stop and the job buttons
    assert "isn&#39;t a readable database" in r.text and "riftbound-card-db update" in r.text


def test_admin_page_shows_scan_statistics(alex: TestClient, con: sqlite3.Connection) -> None:
    db.set_admin(con, "alex", True)
    uid = db.user_id(con, "alex")
    with con:
        con.execute("INSERT INTO scans (id, user_id, photo_file, scanned_at, scanned_by) VALUES (1, ?, 'p', '2026-11-16T10:00:00+00:00', ?)", (uid, uid))
        con.execute("INSERT INTO scan_cards (scan_id, position, corners, predicted_id, predicted_score, chosen_id) VALUES (1, 1, '[]', 'c1', 0.9, 'c1')")
        con.execute("INSERT INTO scan_cards (scan_id, position, corners, predicted_id, predicted_score, chosen_id) VALUES (1, 2, '[]', 'c2', 0.9, NULL)")
    r = alex.get("/admin")
    assert "2026-W47" in r.text and "first guess kept" in r.text


def test_no_login_admin(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    client = TestClient(create_app(no_login_config("me", tmp_path)), base_url=LOCAL)
    assert client.get("/admin").status_code == 404
    db.set_admin(con, "me", True)
    assert client.get("/admin").status_code == 200


def test_admin_page_shows_every_results_section(alex: TestClient, con: sqlite3.Connection, tmp_path: Path) -> None:
    db.set_admin(con, "alex", True)
    paths = DataPaths(tmp_path)
    paths.benchmarks.mkdir(parents=True)
    (paths.benchmarks / "20261116T100000Z-seed0.json").write_text(json.dumps({
        "single_cards": {"seed": 0, "samples": 300, "top1": 0.9876, "top3": 1.0, "same_name_top1": 0.997},
        "photos": [{"detector": "ai", "seed": 0, "photos": 40, "cards": 200, "detection_recall": 0.9512,
                    "recall_touching": 0.9, "false_detections": 7, "end_to_end_top1": 0.9, "seconds_per_photo": 1.25}],
    }), encoding="utf-8")
    (paths.identifier_runs / "seed0").mkdir(parents=True)
    (paths.identifier_runs / "seed0" / "report.json").write_text(json.dumps({
        "held_out_cards": 111, "trained_cards": 888, "trained_cards_before": 0.5, "trained_cards_after": 0.6,
        "held_out_before": 0.4, "held_out_after": 0.5, "held_out_tough_before": 0.3, "held_out_tough_after": 0.4,
    }), encoding="utf-8")
    (paths.detector_runs / "card_detector").mkdir(parents=True)
    (paths.detector_runs / "card_detector" / "results.csv").write_text(
        "epoch, metrics/mAP50-95(B)\n1, 0.5\n2, 0.8123\n", encoding="utf-8")
    result = PhotoResult(photo="a.jpg", expected_cards=10, found_cards=9, labelled=8, names_right=7, wrong=["Lux"], seconds=1.0)
    extra = PhotoResult(photo="b.jpg", expected_cards=2, found_cards=4, labelled=0, names_right=0, wrong=[], seconds=1.0)
    save_real_results([result, extra], {"cards": 6, "right": 5, "skipped": 1}, {"head": "/m/my_head.npy", "detector": "classic"},
                      paths.benchmarks_real / "20261117T083000Z.json")

    r = alex.get("/admin")
    assert r.status_code == 200
    assert "98.8%" in r.text  # simulated top-1
    assert "60.0%" in r.text  # identifier, trained cards after
    assert "0.812" in r.text  # detector training
    # real photos: found / expected (b.jpg's 2 extra are false finds, not found cards), right / labelled
    assert "11/12" in r.text and "7/8 (87.5%)" in r.text
    assert "false finds (not cards)" in r.text
    assert "2026-11-17" in r.text and "my_head.npy" in r.text and "classic" in r.text
    assert "Held-out scans" in r.text and "5/6" in r.text


# --- Actions: jobs, comparison, install -------------------------------------------------


class ReloadRecorder:
    """A scanner that only records reloads (no models; this file never scans)."""

    def __init__(self) -> None:
        self.reloads = 0

    def scan(self, photo: Image.Image) -> list[ScannedCard]:
        return []

    def reload(self) -> None:
        self.reloads += 1


@pytest.fixture
def admin(alex: TestClient, con: sqlite3.Connection) -> TestClient:
    db.set_admin(con, "alex", True)
    return alex


def fake_job(paths: DataPaths, job_id: str, kind: str, exit_code: int | None, log: str = "") -> Path:
    """A job folder as the runner leaves it. pid = this process with no exit code reads as running."""
    folder = paths.admin_jobs / job_id
    folder.mkdir(parents=True)
    jobs.write_job(folder, jobs.Job(job_id, kind, "alex", "2026-11-17T09:00:00+00:00", os.getpid(),
                                    None if exit_code is None else "2026-11-17T09:10:00+00:00", exit_code, 1))
    (folder / "log.txt").write_text(log, encoding="utf-8")
    return folder


def compared_training(paths: DataPaths, candidate_right: int = 8, kind: str = "train-identifier",
                      job_id: str = "20261117T090000Z") -> Path:
    """A finished training job whose comparison was written by the real models_used and
    save_real_results, measuring the models in use now (models_in_use: the head may be missing)."""
    folder = fake_job(paths, job_id, kind, 0)
    model = jobs.TRAINED_MODEL[kind]
    candidate = jobs.candidate_file(model, paths)
    candidate.parent.mkdir(parents=True, exist_ok=True)
    candidate.write_bytes(b"new " + model.encode())
    head, detector = compare.HEAD_PATH, compare.DETECTOR_PATH
    photo = PhotoResult(photo="a.jpg", expected_cards=10, found_cards=9, labelled=8, names_right=7, wrong=[], seconds=1.0)
    save_real_results([photo], None, models_used(head, detector), folder / "installed.json")
    better = PhotoResult(photo="a.jpg", expected_cards=10, found_cards=9, labelled=8, names_right=candidate_right,
                         wrong=[], seconds=1.0)
    scored = models_used(candidate, detector) if model == "identifier" else models_used(head, candidate)
    save_real_results([better], None, scored, folder / "candidate.json")
    return folder


@pytest.fixture
def models_in_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the installers at a temporary models/ so no test ever replaces the real models.
    The detector in use exists (the AI detector is the default); the head does not yet."""
    models = tmp_path / "models"
    models.mkdir()
    (models / "card_detector.pt").write_bytes(b"detector in use")
    monkeypatch.setattr(compare, "HEAD_PATH", models / "identify_head.npy")
    monkeypatch.setattr(compare, "DETECTOR_PATH", models / "card_detector.pt")
    return models


def model_files(models: Path) -> dict[str, bytes]:
    return {f.name: f.read_bytes() for f in sorted(models.iterdir())}


UNTOUCHED = {"card_detector.pt": b"detector in use"}


def test_start_and_show_job(admin: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []

    def record(paths: DataPaths, kind: str, started_by: str, **rest: object) -> None:
        calls.append((paths.root, kind, started_by, rest))

    monkeypatch.setattr(jobs, "start_job", record)
    r = admin.post("/admin/jobs", data={"kind": "update", "python": "evil", "cli": "evil"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert calls == [(tmp_path, "update", "alex", {})]  # no form value reaches python= or cli=


def test_starting_an_unknown_job_is_refused(admin: TestClient, tmp_path: Path) -> None:
    r = admin.post("/admin/jobs", data={"kind": "rm -rf"}, follow_redirects=False)
    assert r.status_code == 400 and "Unknown job kind" in r.text and "Actions" in r.text
    assert not DataPaths(tmp_path).admin_jobs.exists() or not any(DataPaths(tmp_path).admin_jobs.iterdir())


def test_page_follows_a_running_job(admin: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_job(DataPaths(tmp_path), "20261117T090000Z", "train-detector", None, log="epoch 1\n<script>x</script>\n")
    r = admin.get("/admin")
    assert '<meta http-equiv="refresh" content="5">' in r.text
    assert "Retrain the card detector" in r.text and "running" in r.text
    assert "epoch 1" in r.text and "&lt;script&gt;" in r.text and "<script>x" not in r.text
    assert r.text.count("disabled") >= len(jobs.JOB_KINDS) and 'action="/admin/jobs/stop"' in r.text
    stopped: list[DataPaths] = []
    monkeypatch.setattr(jobs, "stop_job", stopped.append)
    r = admin.post("/admin/jobs/stop", follow_redirects=False)
    assert r.status_code == 303 and len(stopped) == 1


def test_page_without_a_running_job(admin: TestClient, tmp_path: Path) -> None:
    fake_job(DataPaths(tmp_path), "20261117T090000Z", "evaluate", 1, log="Traceback?")
    r = admin.get("/admin")
    assert 'http-equiv="refresh"' not in r.text and 'action="/admin/jobs/stop"' not in r.text
    assert "failed" in r.text and "Traceback?" in r.text
    assert "disabled" not in r.text and "Simulated benchmark" in r.text and "~2 min" in r.text


def test_non_admin_cannot_start_jobs(alex: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                     models_in_use: Path) -> None:
    started: list[str] = []
    monkeypatch.setattr(jobs, "start_job", lambda *a, **k: started.append("start"))
    monkeypatch.setattr(jobs, "stop_job", lambda *a, **k: started.append("stop"))
    compared_training(DataPaths(tmp_path))
    assert alex.post("/admin/jobs", data={"kind": "update"}).status_code == 404
    assert alex.post("/admin/jobs/stop").status_code == 404
    assert alex.post("/admin/install", data={"job_id": "20261117T090000Z"}).status_code == 404
    assert started == [] and model_files(models_in_use) == UNTOUCHED


def test_install_refused_without_passing_comparison(admin: TestClient, tmp_path: Path, models_in_use: Path) -> None:
    paths = DataPaths(tmp_path)
    # No such job.
    r = admin.post("/admin/install", data={"job_id": "20261117T090000Z"})
    assert r.status_code == 400 and "There is no job" in r.text
    # A comparison where the candidate gets fewer names right.
    folder = compared_training(paths, candidate_right=6)
    r = admin.post("/admin/install", data={"job_id": folder.name})
    assert r.status_code == 400 and "worse" in r.text
    # A passing comparison, but the candidate was retrained after it was measured.
    shutil.rmtree(folder)
    shutil.rmtree(paths.identifier_runs)
    folder = compared_training(paths)
    (paths.identifier_runs / "seed0" / "identify_head.npy").write_bytes(b"retrained since")
    r = admin.post("/admin/install", data={"job_id": folder.name})
    assert r.status_code == 400 and "changed since" in r.text
    # A job that is not a training job, and a training job that did not finish.
    fake_job(paths, "20261117T100000Z", "evaluate", 0)
    assert admin.post("/admin/install", data={"job_id": "20261117T100000Z"}).status_code == 400
    fake_job(paths, "20261117T110000Z", "train-identifier", 1)
    assert admin.post("/admin/install", data={"job_id": "20261117T110000Z"}).status_code == 400
    assert model_files(models_in_use) == UNTOUCHED


def test_install_copies_and_reloads(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection,
                                    models_in_use: Path) -> None:
    scanner = ReloadRecorder()
    client = TestClient(create_app(make_config(tmp_path), login=google, scanner=scanner))
    sign_in(client)
    db.set_admin(con, "alex", True)
    folder = compared_training(DataPaths(tmp_path))

    page = client.get("/admin").text
    assert "Names right" in page and "7/8" in page and "8/8" in page and 'action="/admin/install"' in page
    r = client.post("/admin/install", data={"job_id": folder.name}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin?installed=train-identifier&loaded=1"
    assert (models_in_use / "identify_head.npy").read_bytes() == b"new identifier" and scanner.reloads == 1
    page = client.get(r.headers["location"]).text
    assert "installed and loaded" in page
    assert "Commit models/identify_head.npy with these numbers in the message (CLAUDE.md)." in page
    # The model is in use now: no second Install button for it.
    assert 'action="/admin/install"' not in page and "Installed: this new model is the one in use." in page


def test_losing_comparison_offers_no_install(admin: TestClient, tmp_path: Path, models_in_use: Path) -> None:
    compared_training(DataPaths(tmp_path), candidate_right=6)
    page = admin.get("/admin").text
    assert "Names right" in page and 'action="/admin/install"' not in page


def test_install_detector_through_the_gate(admin: TestClient, tmp_path: Path, models_in_use: Path) -> None:
    """The detector_sha256 side of the gate; no scanner is loaded, so the banner says installed, not loaded."""
    folder = compared_training(DataPaths(tmp_path), kind="train-detector")
    r = admin.post("/admin/install", data={"job_id": folder.name}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin?installed=train-detector"
    assert (models_in_use / "card_detector.pt").read_bytes() == b"new detector"
    page = admin.get(r.headers["location"]).text
    assert "New model installed." in page and "Commit models/card_detector.pt" in page


def test_install_refused_when_the_model_in_use_changed(admin: TestClient, tmp_path: Path, models_in_use: Path) -> None:
    """A comparison against an older model in use (git pull, CLI --install, the other kind installed)."""
    paths = DataPaths(tmp_path)
    folder = compared_training(paths)
    (models_in_use / "card_detector.pt").write_bytes(b"newer detector, pulled")  # the other model changed
    page = admin.get("/admin").text
    assert 'action="/admin/install"' not in page and "The model in use changed since this comparison." in page
    r = admin.post("/admin/install", data={"job_id": folder.name})
    assert r.status_code == 400 and "The model in use changed since this comparison." in r.text
    assert "Train again so the comparison measures the model in use." in r.text
    (models_in_use / "card_detector.pt").write_bytes(b"detector in use")
    (models_in_use / "identify_head.npy").write_bytes(b"a head installed from the CLI")  # this model appeared
    assert admin.post("/admin/install", data={"job_id": folder.name}).status_code == 400
    assert (models_in_use / "identify_head.npy").read_bytes() == b"a head installed from the CLI"


def test_install_refused_while_a_job_runs(admin: TestClient, tmp_path: Path, models_in_use: Path) -> None:
    paths = DataPaths(tmp_path)
    folder = compared_training(paths)
    fake_job(paths, "20261117T120000Z", "train-identifier", None)  # running: rewrites the candidate
    page = admin.get("/admin").text
    assert "Names right" in page and 'action="/admin/install"' not in page
    r = admin.post("/admin/install", data={"job_id": folder.name})
    assert r.status_code == 400 and "A job is running" in r.text
    assert model_files(models_in_use) == UNTOUCHED


def test_install_refused_when_runs_measured_different_things(admin: TestClient, tmp_path: Path,
                                                             models_in_use: Path) -> None:
    folder = compared_training(DataPaths(tmp_path))
    data = json.loads((folder / "candidate.json").read_text(encoding="utf-8"))
    data["photos"][0]["expected_cards"] = 12
    (folder / "candidate.json").write_text(json.dumps(data), encoding="utf-8")
    assert "The two runs measured different photos or scans." in admin.get("/admin").text
    r = admin.post("/admin/install", data={"job_id": folder.name})
    assert r.status_code == 400 and "measured different photos or scans" in r.text
    assert model_files(models_in_use) == UNTOUCHED


def test_damaged_comparison_shows_on_the_page(admin: TestClient, tmp_path: Path, models_in_use: Path) -> None:
    folder = compared_training(DataPaths(tmp_path))
    (folder / "candidate.json").write_text(json.dumps({"models": {}, "photos": [{}], "scans": None}), encoding="utf-8")
    r = admin.get("/admin")
    assert r.status_code == 200 and "not an evaluate-real result" in r.text
    assert admin.post("/admin/install", data={"job_id": folder.name}).status_code == 400


class BrokenReload(ReloadRecorder):
    def reload(self) -> None:
        raise RuntimeError("CUDA? no, just broken")


def test_install_says_so_when_reload_fails(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection,
                                           models_in_use: Path) -> None:
    client = TestClient(create_app(make_config(tmp_path), login=google, scanner=BrokenReload()))
    sign_in(client)
    db.set_admin(con, "alex", True)
    folder = compared_training(DataPaths(tmp_path))
    r = client.post("/admin/install", data={"job_id": folder.name})
    assert r.status_code == 500 and "installed, but the app could not load it" in r.text and "Restart" in r.text
    assert "and loaded" not in r.text and "Commit models/identify_head.npy" in r.text
    assert (models_in_use / "identify_head.npy").read_bytes() == b"new identifier"


def test_figure_needs_admin(alex: TestClient, tmp_path: Path) -> None:
    (tmp_path / "figures").mkdir(parents=True)
    (tmp_path / "figures" / "accuracy-over-time.png").write_bytes(b"png")
    assert alex.get("/admin/figures/accuracy-over-time.png").status_code == 404


def test_unknown_figure_is_404(admin: TestClient, tmp_path: Path) -> None:
    (tmp_path / "figures").mkdir(parents=True)
    (tmp_path / "figures" / "secret.png").write_bytes(b"png")
    assert admin.get("/admin/figures/secret.png").status_code == 404
    assert admin.get("/admin/figures/..%2Fcollection.db").status_code == 404


def test_figure_served_and_missing_says_how_to_make_it(admin: TestClient, tmp_path: Path) -> None:
    r = admin.get("/admin/figures/accuracy-over-time.png")
    assert r.status_code == 404 and "Redraw figures" in r.text
    (tmp_path / "figures").mkdir(parents=True)
    (tmp_path / "figures" / "accuracy-over-time.png").write_bytes(b"png")
    r = admin.get("/admin/figures/accuracy-over-time.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == b"png"


def test_page_lists_written_and_skipped_figures(admin: TestClient, tmp_path: Path) -> None:
    (tmp_path / "figures").mkdir(parents=True)
    (tmp_path / "figures" / "accuracy-over-time.png").write_bytes(b"png")
    text = admin.get("/admin").text
    assert 'href="/admin/figures/accuracy-over-time.png"' in text
    assert "Not drawn: press Redraw figures" in text and "Redraw figures" in text


def test_page_shows_why_a_figure_was_skipped(admin: TestClient, tmp_path: Path) -> None:
    (tmp_path / "figures").mkdir(parents=True)
    (tmp_path / "figures" / "skipped.json").write_text(json.dumps({"accuracy-over-time.png": "no scans yet"}))
    assert "Not drawn: no scans yet" in admin.get("/admin").text
    (tmp_path / "figures" / "skipped.json").write_text("{broken")
    assert admin.get("/admin").status_code == 200


def test_page_warns_not_to_scan_the_test_photos(admin: TestClient) -> None:
    assert "Don't scan your labelled real photos (data/real_photos/) in the app" in admin.get("/admin").text


@pytest.fixture
def no_login_admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, models_in_use: Path) -> tuple[TestClient, list[str]]:
    """Test mode (`web --no-login`) with an admin: signed in without any cookie, so a page on
    another site could make the browser post to the admin forms. Records what was started."""
    con = db.connect(tmp_path / "collection.db")
    db.set_admin(con, "me", True)
    actions: list[str] = []
    monkeypatch.setattr(jobs, "start_job", lambda *a, **k: actions.append("start"))
    monkeypatch.setattr(jobs, "stop_job", lambda *a, **k: actions.append("stop"))
    compared_training(DataPaths(tmp_path))
    return TestClient(create_app(no_login_config("me", tmp_path)), base_url=LOCAL), actions


def test_cross_site_admin_posts_are_refused(no_login_admin: tuple[TestClient, list[str]], models_in_use: Path) -> None:
    client, actions = no_login_admin
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
        for url, data in (("/admin/jobs", {"kind": "update"}), ("/admin/jobs/stop", {}),
                          ("/admin/install", {"job_id": "20261117T090000Z"})):
            r = client.post(url, data=data, headers=headers, follow_redirects=False)
            assert r.status_code == 403 and "another site" in r.text, (url, headers)
    assert actions == [] and model_files(models_in_use) == UNTOUCHED


def test_same_origin_admin_posts_work(no_login_admin: tuple[TestClient, list[str]], tmp_path: Path) -> None:
    client, actions = no_login_admin
    for headers in ({"Origin": LOCAL, "Sec-Fetch-Site": "same-origin"},
                    {"Origin": "http://localhost:8000"},  # the configured PUBLIC_URL (a tunnel, say)
                    {}):  # curl, scripts: neither header
        r = client.post("/admin/jobs", data={"kind": "update"}, headers=headers, follow_redirects=False)
        assert r.status_code == 303, headers
    assert actions == ["start"] * 3


def test_damaged_result_files_only_break_their_own_section(admin: TestClient, tmp_path: Path) -> None:
    """A damaged newest file shows its error in its section; the rest of the page (Stop,
    Redraw figures) stays usable."""
    paths = DataPaths(tmp_path)
    paths.benchmarks_real.mkdir(parents=True)
    (paths.benchmarks / "20261116T100000Z-seed0.json").write_text("{bad")
    (paths.benchmarks_real / "20261116T100000Z.json").write_text('{"photos": [{"found_cards": 1}]}')  # keys missing
    (paths.identifier_runs / "seed0").mkdir(parents=True)
    (paths.identifier_runs / "seed0" / "report.json").write_text("[]")
    (paths.detector_runs / "card_detector").mkdir(parents=True)
    (paths.detector_runs / "card_detector" / "results.csv").write_text("epoch, wrong\n1, x\n")
    fake_job(paths, "20261117T090000Z", "evaluate", None)  # running
    r = admin.get("/admin")
    assert r.status_code == 200
    assert r.text.count('class="panel error-box"') == 4
    assert 'action="/admin/jobs/stop"' in r.text and "Redraw figures" in r.text


def finished_update(paths: DataPaths, finished_at: str) -> None:
    folder = paths.admin_jobs / "20261117T090000Z"
    folder.mkdir(parents=True)
    jobs.write_job(folder, jobs.Job("20261117T090000Z", "update", "alex", "2026-11-17T09:00:00+00:00", None,
                                    finished_at, 0, 2))


def test_finished_update_asks_for_a_restart(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> None:
    """The scanner loaded the catalog and index at start-up; an update since then needs a restart.
    An update from before this start, or no scanner loaded at all, needs none."""
    with_scanner = TestClient(create_app(make_config(tmp_path), login=google, scanner=ReloadRecorder()))
    sign_in(with_scanner)
    db.set_admin(con, "alex", True)
    finished_update(DataPaths(tmp_path), jobs.now())
    assert "Restart the web app so scanning knows the new cards." in with_scanner.get("/admin").text
    without_scanner = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(without_scanner)
    assert "Restart the web app" not in without_scanner.get("/admin").text


def test_update_from_before_this_start_asks_nothing(tmp_path: Path, google: FakeGoogle, con: sqlite3.Connection) -> None:
    client = TestClient(create_app(make_config(tmp_path), login=google, scanner=ReloadRecorder()))
    sign_in(client)
    db.set_admin(con, "alex", True)
    finished_update(DataPaths(tmp_path), "2020-01-01T00:00:00+00:00")
    assert "Restart the web app" not in client.get("/admin").text

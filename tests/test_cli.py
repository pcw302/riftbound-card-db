"""The multi-user commands, run through the real command-line entry point (cli.main).

Each test gets its own data folder with a small catalog, so nothing touches the
real data/ folder and no AI model is loaded.
"""

from pathlib import Path

import httpx
import pytest

from conftest import BASE_SET, make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.cli import catalog as cli_catalog
from riftbound_card_db.cli import main
from riftbound_card_db.collection import db


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """A data folder with a catalog of 3 cards; 'me' owns 2 x Jinx and 1 x Lux; user 'alex' exists."""
    folder = tmp_path / "data"
    cards = [make_card(1, name="Jinx - Rebel"), make_card(2, name="Jinx - Loose Cannon"), make_card(3, name="Lux")]
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), folder / "catalog.db")
    con = db.connect(folder / "collection.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1", "c1", "c3"], folder / "catalog.db")
    db.add_user(con, "alex")
    con.close()
    return folder


def run(data_dir: Path, *arguments: str) -> int:
    return main(["--data-dir", str(data_dir), *arguments])


def test_user_add_and_list(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "user", "add", "sam") == 0
    assert run(data_dir, "user", "list") == 0
    assert capsys.readouterr().out.split() == ["Added", "user", "'sam'.", "me", "alex", "sam"]


def test_user_email_lets_a_google_account_claim_a_user(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "user", "email", "me", "Me@Gmail.com") == 0
    assert run(data_dir, "user", "list") == 0
    assert capsys.readouterr().out.splitlines()[-2:] == ["me  <me@gmail.com>", "alex"]
    assert run(data_dir, "user", "email", "alex", "me@gmail.com") == 1  # one user per email
    assert "already has the email" in capsys.readouterr().err
    assert run(data_dir, "user", "email", "me") == 1
    assert "needs a user and an email" in capsys.readouterr().err


def test_user_add_needs_a_name(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "user", "add") == 1
    assert "needs a name" in capsys.readouterr().err


def test_collection_is_private_until_shared(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "collection", "--user", "alex", "--owner", "me") == 1
    assert "permission to view" in capsys.readouterr().err

    assert run(data_dir, "share", "alex", "--level", "view", "--user", "me") == 0
    assert run(data_dir, "collection", "--user", "alex", "--owner", "me") == 0
    output = capsys.readouterr().out
    assert "3 cards, 2 different" in output
    assert "Jinx - Rebel" in output

    assert run(data_dir, "share", "alex", "--level", "none", "--user", "me") == 0
    assert run(data_dir, "collection", "--user", "alex", "--owner", "me") == 1


def test_view_permission_cannot_remove_but_edit_can(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(data_dir, "share", "alex", "--level", "view", "--user", "me")
    assert run(data_dir, "remove", "lux", "--user", "alex", "--owner", "me") == 1
    assert "permission to change" in capsys.readouterr().err

    run(data_dir, "share", "alex", "--level", "edit", "--user", "me")
    assert run(data_dir, "remove", "lux", "--user", "alex", "--owner", "me") == 0
    assert "0 left" in capsys.readouterr().out


def test_remove_by_name(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "remove", "REBEL", "--user", "me") == 0  # part of the name, any capitals
    assert "Removed 1 x Jinx - Rebel" in capsys.readouterr().out
    assert run(data_dir, "remove", "rebel", "--count", "5", "--user", "me") == 0  # more than the 1 copy left
    output = capsys.readouterr().out
    assert "Removed 1 x Jinx - Rebel" in output  # says what was really removed
    assert "0 left" in output


def test_remove_ambiguous_name_lists_card_ids(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    con = db.connect(data_dir / "collection.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c2"], data_dir / "catalog.db")  # now two different Jinx cards
    con.close()
    assert run(data_dir, "remove", "jinx", "--user", "me") == 1
    error = capsys.readouterr().err
    assert "2 cards match 'jinx'" in error
    assert "c1" in error and "c2" in error
    assert "card id" in error  # the suggested fix

    assert run(data_dir, "remove", "c2", "--user", "me") == 0  # the card id always works


def test_remove_card_not_in_collection(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "remove", "teemo", "--user", "me") == 1
    assert "No card matching 'teemo'" in capsys.readouterr().err


def test_number_options_must_be_positive(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # argparse itself rejects these, before any command runs (exit code 2 = bad option).
    with pytest.raises(SystemExit) as exc:
        run(data_dir, "remove", "lux", "--count", "0", "--user", "me")
    assert exc.value.code == 2
    assert "must be 1 or more, not 0" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        run(data_dir, "evaluate", "--samples", "lots")
    assert "'lots' is not a whole number" in capsys.readouterr().err


def test_ctrl_c_stops_quietly(data_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from riftbound_card_db import cli

    def pressed_ctrl_c(args: object, paths: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setitem(cli.COMMANDS, "collection", pressed_ctrl_c)
    assert run(data_dir, "collection", "--user", "me") == 130
    assert "Cancelled." in capsys.readouterr().err


def test_scan_into_someone_elses_collection_is_refused_first(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # There is no search index in this data folder, so if the permission check
    # didn't come first, the error would be about the index instead.
    assert run(data_dir, "scan", "photo.jpg", "--user", "alex", "--owner", "me") == 1
    assert "permission to change" in capsys.readouterr().err


def test_unknown_user_gets_a_fix(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "collection", "--user", "sam") == 1
    assert "user add sam" in capsys.readouterr().err


def test_collection_commands_need_a_user(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # There is no default user, so a command never acts on someone's collection by accident.
    with pytest.raises(SystemExit):  # argparse stops with its usage message
        run(data_dir, "collection")
    assert "required: --user" in capsys.readouterr().err
    assert run(data_dir, "web", "--no-login") == 1
    assert "--user NAME" in capsys.readouterr().err


def test_web_without_login_only_listens_on_this_computer(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "web", "--no-login", "--host", "0.0.0.0", "--user", "me") == 1
    assert "only listens on this computer" in capsys.readouterr().err
    assert run(data_dir, "web", "--no-login", "--user", "nobody") == 1  # checked before the server starts
    assert "no user called 'nobody'" in capsys.readouterr().err


def test_foil_copies_in_scan_less_commands(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    con = db.connect(data_dir / "collection.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1"], data_dir / "catalog.db", finish="foil")
    assert run(data_dir, "collection", "--user", "me") == 0
    assert "Jinx - Rebel  (1 foil)" in capsys.readouterr().out  # 2 normal + 1 foil = 3
    assert run(data_dir, "remove", "rebel", "--foil", "--user", "me") == 0
    assert "Removed 1 foil x Jinx - Rebel (TST #1, Common); 0 foil left" in capsys.readouterr().out
    assert db.collection_finishes(con, me, me)["c1"] == {"normal": 2}


# --- import (bulk add) -------------------------------------------------------------------


def write_list(tmp_path: Path, text: str, name: str = "list.txt") -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_import_dry_run_shows_the_preview_and_saves_nothing(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(data_dir, "import", write_list(tmp_path, "2 Lux\nJinx - Rebl\nNope"), "--dry-run", "--user", "me") == 0
    out = capsys.readouterr().out
    assert "exact" in out and "Lux" in out
    assert "check" in out and "Jinx - Rebel" in out  # close name: a suggestion
    assert "not found" in out and "Nope" in out
    assert "3 lines: 1 exact, 1 to check, 1 not found" in out
    con = db.connect(data_dir / "collection.db")
    me = db.user_id(con, "me")
    assert db.collection(con, me, me) == {"c1": 2, "c3": 1}


def test_import_auto_adds_exact_matches_only(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "import", write_list(tmp_path, "2 Lux foil\nJinx - Rebl"), "--auto", "--user", "me") == 0
    assert "Added 2 copies" in capsys.readouterr().out
    con = db.connect(data_dir / "collection.db")
    me = db.user_id(con, "me")
    assert db.collection_finishes(con, me, me) == {"c1": {"normal": 2}, "c3": {"normal": 1, "foil": 2}}
    assert db.recent_imports(con, me, me)[0].source == "text"


def test_import_asks_before_adding(
    data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    csv = write_list(tmp_path, "Quantity,Name\n1,Jinx - Loose Cannon\n", "list.csv")
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert run(data_dir, "import", csv, "--user", "alex") == 0
    assert "Nothing added" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert run(data_dir, "import", csv, "--user", "alex") == 0
    con = db.connect(data_dir / "collection.db")
    alex = db.user_id(con, "alex")
    assert db.collection(con, alex, alex) == {"c2": 1}
    assert db.recent_imports(con, alex, alex)[0].source == "csv"


def test_import_into_someone_elses_collection_needs_edit(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "import", write_list(tmp_path, "Lux"), "--auto", "--user", "alex", "--owner", "me") == 1
    assert "permission to change" in capsys.readouterr().err


def test_import_missing_file(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "import", str(tmp_path / "nope.txt"), "--user", "me") == 1
    assert "No such file" in capsys.readouterr().err


def test_demo_users_cover_every_sharing_case(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "demo-users", "--user", "me") == 0
    out = capsys.readouterr().out
    assert "demo-cleo" in out
    assert "web --no-login --user me" in out and "demo-users --remove --user me" in out  # the hints work as printed
    con = db.connect(data_dir / "collection.db")
    me, ana, ben, cleo, dev = (db.user_id(con, n) for n in ["me", "demo-ana", "demo-ben", "demo-cleo", "demo-dev"])
    assert (db.permission(con, me, ana), db.permission(con, me, ben), db.permission(con, me, cleo)) == ("view", "edit", None)
    assert db.permission(con, ana, me) == "view" and db.permission(con, ana, cleo) == "view"
    # The catalog only has 3 cards, so the demo users own all of them (some maybe as foil).
    assert set(db.collection(con, ana, ana)) == {"c1", "c2", "c3"}
    assert db.collection(con, me, dev) == {}
    con.close()
    assert run(data_dir, "demo-users", "--user", "me") == 1  # twice would duplicate; refuse with the fix
    assert "--remove" in capsys.readouterr().err


def test_demo_users_remove_deletes_only_demo_users(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "demo-users", "--user", "me") == 0
    con = db.connect(data_dir / "collection.db")
    ben = db.user_id(con, "demo-ben")
    db.add_cards(con, ben, db.user_id(con, "me"), ["c2"], data_dir / "catalog.db")  # ben has edit access to mine
    con.close()
    assert run(data_dir, "demo-users", "--remove", "--user", "me") == 0
    assert "Removed 4 demo user(s)" in capsys.readouterr().out
    con = db.connect(data_dir / "collection.db")
    assert db.user_names(con) == ["me", "alex"]
    me = db.user_id(con, "me")
    assert db.shares_of(con, me) == [] and db.shared_with(con, me) == []
    assert db.collection(con, me, me) == {"c1": 2, "c2": 1, "c3": 1}  # my cards stay, even ones ben added
    con.close()
    assert run(data_dir, "demo-users", "--remove", "--user", "me") == 0
    assert "no demo users" in capsys.readouterr().out


def test_demo_users_refuse_a_demo_user_as_you(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "demo-users", "--user", "demo-x") == 1
    assert "demo user itself" in capsys.readouterr().err


def test_key_cards_needs_prices(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "key-cards", "--user", "me") == 1
    assert "riftbound-card-db prices" in capsys.readouterr().err


def test_user_admin(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "user", "admin", "me") == 0
    assert run(data_dir, "user", "list") == 0
    assert capsys.readouterr().out.splitlines()[-2:] == ["me  (admin)", "alex"]
    assert run(data_dir, "user", "admin", "me", "--remove") == 0
    assert run(data_dir, "user", "list") == 0
    assert capsys.readouterr().out.splitlines()[-2:] == ["me", "alex"]
    assert run(data_dir, "user", "admin", "nobody") == 1
    assert "user add" in capsys.readouterr().err
    assert run(data_dir, "user", "admin") == 1
    assert "needs a user" in capsys.readouterr().err


def test_missing_head_is_explained(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "nope.npy"
    assert run(data_dir, "evaluate-real", "--head", str(missing)) == 1
    error = capsys.readouterr().err
    assert str(missing) in error and "train-identifier" in error


def test_detector_weights_need_the_ai_detector(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    weights = tmp_path / "w.pt"
    weights.write_bytes(b"x")
    assert run(data_dir, "evaluate-real", "--detector", "classic", "--detector-weights", str(weights)) == 1
    error = capsys.readouterr().err
    assert "only apply to the AI detector" in error and "--detector ai" in error


def test_train_identifier_with_scans_needs_confirmed_scans(data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "train-identifier", "--with-scans") == 1  # stops before any model loads
    out = capsys.readouterr()
    assert "No confirmed scans to train on." in out.out + out.err
    assert "without --with-scans" in out.out + out.err


def fake_sets_api(monkeypatch: pytest.MonkeyPatch, sets: list[dict[str, object]]) -> None:
    """Make check-sets talk to a fake /sets endpoint instead of the network."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": sets, "total": len(sets), "page": 1, "size": 100, "pages": 1})

    monkeypatch.setattr(
        cli_catalog, "make_client",
        lambda: httpx.Client(base_url="https://fake", transport=httpx.MockTransport(handler)),
    )


def test_check_sets_names_a_new_set(
    data_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_sets_api(monkeypatch, [BASE_SET, {**BASE_SET, "set_id": "RAD", "name": "Radiance"}])
    assert run(data_dir, "check-sets") == 0
    assert "New in the API: RAD (Radiance). Run `update`" in capsys.readouterr().out


def test_check_sets_when_nothing_is_new(
    data_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_sets_api(monkeypatch, [BASE_SET])
    assert run(data_dir, "check-sets") == 0
    assert "No new sets: the catalog has all 1." in capsys.readouterr().out


def test_check_sets_mentions_a_set_the_api_dropped(
    data_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_sets_api(monkeypatch, [{**BASE_SET, "set_id": "RAD", "name": "Radiance"}])
    run(data_dir, "check-sets")
    assert "no longer listed by the API: TST" in capsys.readouterr().out


def test_check_sets_needs_a_catalog(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(tmp_path / "empty", "check-sets") == 1
    captured = capsys.readouterr()
    assert "Run `uv run riftbound-card-db update` first." in captured.err + captured.out


def test_backup_copies_the_collections(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(data_dir, "user", "add", "sam") == 0
    assert run(data_dir, "backup") == 0
    copies = list((data_dir / "backups").glob("collection-*.db"))
    assert len(copies) == 1 and "copy it somewhere else" in capsys.readouterr().out
    assert db.user_names(db.connect(copies[0])) == db.user_names(db.connect(data_dir / "collection.db"))
    assert run(data_dir, "backup", "--to", str(tmp_path / "elsewhere")) == 0
    assert len(list((tmp_path / "elsewhere").glob("collection-*.db"))) == 1


def test_backup_to_a_folder_copies_new_photos(data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(data_dir, "user", "list")  # makes collection.db
    (data_dir / "scans").mkdir()
    (data_dir / "scans" / "abc.jpg").write_bytes(b"photo")
    (data_dir / "scans" / "half.tmp").write_bytes(b"unfinished")  # skipped
    (data_dir / "uploads" / "20261201T000000Z-abc").mkdir(parents=True)
    (data_dir / "uploads" / "20261201T000000Z-abc" / "upload.json").write_text("{}")
    elsewhere = tmp_path / "elsewhere"
    assert run(data_dir, "backup", "--to", str(elsewhere)) == 0
    assert (elsewhere / "scans" / "abc.jpg").read_bytes() == b"photo"
    assert not (elsewhere / "scans" / "half.tmp").exists()
    assert (elsewhere / "uploads" / "20261201T000000Z-abc" / "upload.json").is_file()
    capsys.readouterr()
    assert run(data_dir, "backup", "--to", str(elsewhere)) == 0  # the next backup copies only what's new
    assert "Copied 0 new file(s)" in capsys.readouterr().out
    assert run(data_dir, "backup") == 0  # to data/backups/: photos stay put (same disk)
    assert not (data_dir / "backups" / "scans").exists()


def test_backup_without_a_database_says_so(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(tmp_path / "empty", "backup") == 1
    assert "no collection database" in capsys.readouterr().err


@pytest.fixture
def deck_data_dir(tmp_path: Path, deck_catalog_db: Path) -> Path:
    """A data folder holding the deck test catalog (conftest DECK_CARDS); 'me' owns 2 Fury Rune."""
    folder = tmp_path / "deck_data"
    folder.mkdir()
    (folder / "catalog.db").write_bytes(deck_catalog_db.read_bytes())
    con = db.connect(folder / "collection.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["d10", "d10"], folder / "catalog.db")
    con.close()
    return folder


def test_deck_import_list_show_export(deck_data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    decklist = write_list(tmp_path, "Legend:\n1 Jinx - Loose Cannon\nChampion:\n1 Jinx - Rebel\nRunes:\n6 Fury Rune\n6 Chaos Rune\n")
    assert run(deck_data_dir, "deck", "import", decklist, "--user", "me", "--name", "Test deck") == 0
    assert "Saved deck 1 (Test deck)" in capsys.readouterr().out

    assert run(deck_data_dir, "deck", "list", "--user", "me") == 0
    # No card in the test catalog has a price: say so, never "$0.00".
    assert "   1  no       0/2    Test deck: $0.00 + 2 unpriced" in capsys.readouterr().out

    assert run(deck_data_dir, "deck", "show", "1", "--user", "me") == 0
    shown = capsys.readouterr().out
    assert "  6 Fury Rune\n" in shown  # runes aren't counted as owned or missing
    assert "The main deck has 1 of 40 cards (with the Chosen Champion); add 39." in shown

    assert run(deck_data_dir, "deck", "export", "1", "--user", "me") == 0
    assert capsys.readouterr().out.startswith("Legend:\n1 Jinx - Loose Cannon\n\nChampion:\n1 Jinx - Rebel\n")


def test_deck_of_another_user_and_bad_input(deck_data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run(deck_data_dir, "user", "add", "alex")
    run(deck_data_dir, "deck", "import", write_list(tmp_path, "1 Fury Brawler\n"), "--user", "me")
    capsys.readouterr()
    assert run(deck_data_dir, "deck", "show", "1", "--user", "alex") == 1  # private: as if it didn't exist
    assert "There is no deck 1." in capsys.readouterr().err
    assert run(deck_data_dir, "deck", "show", "--user", "me") == 1
    assert "by its number" in capsys.readouterr().err
    assert run(deck_data_dir, "deck", "import", write_list(tmp_path, "2 Fury Brawlr\n", "bad.txt"), "--user", "me") == 1
    assert "Did you mean Fury Brawler?" in capsys.readouterr().err  # nothing readable: refused


def test_deck_bans_checks_every_name(deck_data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # The test catalog lacks almost every banned card, so the check fails and names them.
    assert run(deck_data_dir, "deck", "bans", "--user", "me") == 1
    error = capsys.readouterr().err
    assert "21 banned name(s) match no card in the catalog" in error and "Reaver's Row" not in error


def test_deck_code_out_and_back_in(deck_data_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                   monkeypatch: pytest.MonkeyPatch) -> None:
    from riftbound_card_db.decks import code

    monkeypatch.setitem(code.SET_NUMBERS, "TST", 9)  # the test cards' set, so they fit in a code
    run(deck_data_dir, "deck", "import", write_list(tmp_path, "1 Jinx - Loose Cannon\n3 Jinx - Rebel\n"), "--user", "me")
    capsys.readouterr()
    assert run(deck_data_dir, "deck", "code", "1", "--user", "me") == 0
    deck_code = capsys.readouterr().out.strip()
    assert code.decode(deck_code).champion == "TST-002"
    assert run(deck_data_dir, "deck", "import", deck_code, "--user", "me") == 0
    assert "Saved deck 2 (Jinx - Loose Cannon deck) from a deck code." in capsys.readouterr().out
    assert run(deck_data_dir, "deck", "import", "missing.txt", "--user", "me") == 1
    assert "missing.txt does not exist, and it isn't a deck code or link." in capsys.readouterr().err

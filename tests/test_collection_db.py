"""Collection database: users, quantities, permissions, scans and schema versions."""

import sqlite3
from pathlib import Path

import pytest

from riftbound_card_db.collection import db
from riftbound_card_db.errors import NotFound, PermissionDenied, PipelineError


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    return db.connect(tmp_path / "collection.db")


def test_new_database_has_default_user_and_version(con: sqlite3.Connection) -> None:
    assert db.user_names(con) == [db.DEFAULT_USER]
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION


def test_reopening_keeps_data(tmp_path: Path, small_catalog_db: Path) -> None:
    con = db.connect(tmp_path / "c.db")
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1"], small_catalog_db)
    con.close()
    con = db.connect(tmp_path / "c.db")
    assert db.collection(con, me, me) == {"c1": 1}
    assert db.user_names(con) == ["me"]  # default user not added twice


def test_database_from_newer_program_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "c.db"
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
    raw.close()
    with pytest.raises(PipelineError, match="newer version"):
        db.connect(path)


def test_quantities_add_up_and_go_down(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1", "c1", "c2"], small_catalog_db)
    assert db.collection(con, me, me) == {"c1": 2, "c2": 1}
    assert db.remove_card(con, me, me, "c1") == 1
    assert db.remove_card(con, me, me, "c2") == 0
    assert db.collection(con, me, me) == {"c1": 1}
    with pytest.raises(PipelineError, match="no normal copies of card c2 in this collection"):
        db.remove_card(con, me, me, "c2")


def test_users(con: sqlite3.Connection) -> None:
    db.add_user(con, "alex")
    assert db.user_names(con) == ["me", "alex"]
    with pytest.raises(PipelineError, match="already exists"):
        db.add_user(con, "alex")
    with pytest.raises(PipelineError, match="no user called 'sam'"):
        db.user_id(con, "sam")


def test_collections_are_private_until_shared(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, alex = db.user_id(con, "me"), db.add_user(con, "alex")
    db.add_cards(con, me, me, ["c1"], small_catalog_db)
    with pytest.raises(PipelineError, match="permission to view"):
        db.collection(con, alex, me)

    db.share(con, me, alex, "view")
    assert db.collection(con, alex, me) == {"c1": 1}
    with pytest.raises(PipelineError, match="permission to change"):
        db.add_cards(con, alex, me, ["c2"], small_catalog_db)

    db.share(con, me, alex, "edit")  # sharing again changes the level
    db.add_cards(con, alex, me, ["c2"], small_catalog_db)
    assert db.collection(con, me, me) == {"c1": 1, "c2": 1}

    db.unshare(con, me, alex)
    assert not db.can_view(con, alex, me)


def test_sharing_rules(con: sqlite3.Connection) -> None:
    me, alex = db.user_id(con, "me"), db.add_user(con, "alex")
    with pytest.raises(PipelineError, match="Unknown permission"):
        db.share(con, me, alex, "admin")
    with pytest.raises(PipelineError, match="its owner"):
        db.share(con, me, me)
    assert db.permission(con, alex, me) is None  # sharing is one-way
    db.share(con, alex, me)
    assert db.permission(con, me, alex) == "view"
    assert db.permission(con, alex, me) is None


def test_listing_shares_both_ways(con: sqlite3.Connection) -> None:
    me, alex, sam = db.user_id(con, "me"), db.add_user(con, "alex"), db.add_user(con, "sam")
    db.share(con, me, sam, "edit")
    db.share(con, me, alex, "view")
    db.share(con, sam, alex, "view")
    assert db.shares_of(con, me) == [db.Share(alex, "alex", "view"), db.Share(sam, "sam", "edit")]
    assert db.shared_with(con, alex) == [db.Share(me, "me", "view"), db.Share(sam, "sam", "view")]
    assert db.shared_with(con, me) == []


def test_save_scan_records_choices_and_adds_cards(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    records = [
        db.ScanCardRecord("[[0,0],[1,0],[1,1],[0,1]]", "c1", 0.9, "c1"),
        db.ScanCardRecord("[[2,0],[3,0],[3,1],[2,1]]", "c2", 0.7, None),  # skipped
        db.ScanCardRecord("[[4,0],[5,0],[5,1],[4,1]]", "c3", 0.8, "c4"),  # corrected by the user
    ]
    scan_id = db.save_scan(con, me, me, "abc.jpg", records, small_catalog_db)
    assert db.collection(con, me, me) == {"c1": 1, "c4": 1}
    rows = con.execute("SELECT position, predicted_id, chosen_id FROM scan_cards WHERE scan_id = ?", (scan_id,))
    assert rows.fetchall() == [(1, "c1", "c1"), (2, "c2", None), (3, "c3", "c4")]


def test_failed_scan_save_changes_nothing(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    good = db.ScanCardRecord("[]", "c1", 0.9, "c1")
    # corners=None breaks the NOT NULL rule, so the second insert fails mid-transaction.
    with pytest.raises(sqlite3.IntegrityError):
        db.save_scan(con, me, me, "abc.jpg", [good, db.ScanCardRecord(None, "c2", 0.9, "c2")], small_catalog_db)  # type: ignore[arg-type]
    assert db.collection(con, me, me) == {}
    assert con.execute("SELECT count(*) FROM scans").fetchone() == (0,)


def test_unknown_card_ids_are_refused(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    with pytest.raises(PipelineError, match="not in the card catalog: typo") as exc:
        db.add_cards(con, me, me, ["c1", "typo"], small_catalog_db)
    assert "search by name" in exc.value.fix
    assert db.collection(con, me, me) == {}  # not even the valid card was added


def test_scan_with_unknown_card_saves_nothing(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    records = [db.ScanCardRecord("[]", "c1", 0.9, "c1"), db.ScanCardRecord("[]", "c2", 0.9, "gone")]
    with pytest.raises(PipelineError, match="gone"):
        db.save_scan(con, me, me, "abc.jpg", records, small_catalog_db)
    assert con.execute("SELECT count(*) FROM scans").fetchone() == (0,)
    assert db.collection(con, me, me) == {}


def test_remove_needs_a_positive_count(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1"], small_catalog_db)
    with pytest.raises(PipelineError, match="Can't remove 0 copies"):
        db.remove_card(con, me, me, "c1", count=0)
    with pytest.raises(PipelineError, match="Can't remove -2 copies"):
        db.remove_card(con, me, me, "c1", count=-2)
    assert db.collection(con, me, me) == {"c1": 1}  # unchanged



def test_version_1_database_is_upgraded_and_keeps_its_data(tmp_path: Path) -> None:
    # Make a database exactly as version 1 of the program did, with one old scan in it.
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA_V1)
    old.execute("PRAGMA user_version = 1")
    old.execute("INSERT INTO users (name, created_at) VALUES ('me', 'then')")
    old.execute("INSERT INTO scans (user_id, photo_file, scanned_at) VALUES (1, 'old.jpg', 'then')")
    old.commit()
    old.close()

    con = db.connect(path)  # opening it runs the missing upgrade steps
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert con.execute("SELECT photo_file, scanned_by FROM scans").fetchall() == [("old.jpg", None)]


def test_scan_records_who_scanned(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, alex = db.user_id(con, "me"), db.add_user(con, "alex")
    db.share(con, me, alex, "edit")
    db.save_scan(con, alex, me, "a.jpg", [db.ScanCardRecord("[]", "c1", 0.9, "c1")], small_catalog_db)
    assert con.execute("SELECT user_id, scanned_by FROM scans").fetchone() == (me, alex)


def test_google_accounts_become_users(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    first = db.user_for_google_account(con, "sub-1", "Sam.Smith@gmail.com", email_verified=True)
    assert db.user_name(con, first) == "sam.smith"
    assert db.user_for_google_account(con, "sub-1", "new-address@gmail.com", email_verified=True) == first
    # A different account with the same name before the @ gets a free name, and an
    # email already used by another user isn't stored twice.
    second = db.user_for_google_account(con, "sub-2", "sam.smith@gmail.com", email_verified=True)
    assert db.user_name(con, second) == "sam.smith2"
    assert db.users_with_emails(con)[-1] == ("sam.smith2", None)


def test_odd_email_names_are_made_safe_for_the_command_line(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    user = db.user_for_google_account(con, "sub-1", "Zoë O'Neil+cards@x.com", email_verified=True)
    assert db.user_name(con, user) == "zooneilcards"
    user = db.user_for_google_account(con, "sub-2", "√@x.com", email_verified=True)
    assert db.user_name(con, user) == "player"


def test_a_claimed_user_cannot_be_claimed_again(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    db.set_email(con, "me", "me@gmail.com")
    assert db.user_for_google_account(con, "sub-1", "me@gmail.com", email_verified=True) == db.user_id(con, "me")
    other = db.user_for_google_account(con, "sub-2", "me@gmail.com", email_verified=True)
    assert other != db.user_id(con, "me")



def test_invite_only_never_creates_a_user(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    with pytest.raises(PermissionDenied, match="hasn't been invited"):
        db.user_for_google_account(con, "sub-1", "Stranger@gmail.com", email_verified=True, create_new=False)
    assert db.user_names(con) == ["me"]
    db.set_email(con, "me", "me@gmail.com")
    with pytest.raises(PermissionDenied):  # an unverified email can't claim an invited user
        db.user_for_google_account(con, "sub-2", "me@gmail.com", email_verified=False, create_new=False)
    me = db.user_for_google_account(con, "sub-2", "me@gmail.com", email_verified=True, create_new=False)
    assert me == db.user_id(con, "me")
    # Once linked, the account is found by its Google id, whatever its email is now.
    assert db.user_for_google_account(con, "sub-2", "new@gmail.com", email_verified=True, create_new=False) == me


def test_set_email_checks_the_address(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "collection.db")
    with pytest.raises(PipelineError, match="doesn't look like an email"):
        db.set_email(con, "me", "not-an-email")


def test_version_3_upgrades_to_finishes(tmp_path: Path) -> None:
    """A collection saved before finishes existed keeps every copy, as 'normal'."""
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    for step, sql in enumerate(db.MIGRATIONS[:3]):
        old.executescript(f"BEGIN; {sql}; PRAGMA user_version = {step + 1}; COMMIT;")
    old.executescript("""
        INSERT INTO users (id, name, created_at) VALUES (1, 'me', 't');
        INSERT INTO collection_entries VALUES (1, 'c1', 3, 'added', 'updated'), (1, 'c2', 1, 'a', 'u');
        INSERT INTO scans (id, user_id, photo_file, scanned_at) VALUES (1, 1, 'p.jpg', 't');
        INSERT INTO scan_cards VALUES (1, 1, '[]', 'c1', 0.9, 'c1');
    """)
    old.close()

    con = db.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert con.execute("SELECT card_id, finish, quantity, added_at FROM collection_entries ORDER BY card_id").fetchall() == [
        ("c1", "normal", 3, "added"), ("c2", "normal", 1, "a"),
    ]
    assert con.execute("SELECT chosen_id, chosen_finish FROM scan_cards").fetchall() == [("c1", None)]  # unknown


def test_normal_and_foil_copies_are_counted_apart(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1", "c1"], small_catalog_db)
    db.add_cards(con, me, me, ["c1", "c2"], small_catalog_db, finish="foil")
    assert db.collection(con, me, me) == {"c1": 3, "c2": 1}  # both finishes together
    assert db.collection_finishes(con, me, me) == {"c1": {"foil": 1, "normal": 2}, "c2": {"foil": 1}}
    assert db.remove_card(con, me, me, "c1", finish="foil") == 0
    assert db.collection_finishes(con, me, me) == {"c1": {"normal": 2}, "c2": {"foil": 1}}
    with pytest.raises(PipelineError, match="no normal copies of card c2"):
        db.remove_card(con, me, me, "c2")  # the only copy is foil
    with pytest.raises(PipelineError, match="Unknown finish 'etched'"):
        db.add_cards(con, me, me, ["c1"], small_catalog_db, finish="etched")


def test_a_scan_records_each_cards_finish(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    records = [db.ScanCardRecord("[]", "c1", 0.9, "c1", "foil"), db.ScanCardRecord("[]", "c2", 0.4, None, "foil")]
    db.save_scan(con, me, me, "p.jpg", records, small_catalog_db)
    assert db.collection_finishes(con, me, me) == {"c1": {"foil": 1}}
    assert con.execute("SELECT chosen_finish FROM scan_cards ORDER BY position").fetchall() == [("foil",), (None,)]


def test_add_copies_adds_many_at_once(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1"], small_catalog_db)
    db.add_copies(con, me, me, {("c1", "normal"): 3, ("c1", "foil"): 2, ("c2", "normal"): 1}, small_catalog_db)
    assert db.collection_finishes(con, me, me) == {"c1": {"normal": 4, "foil": 2}, "c2": {"normal": 1}}


def test_add_copies_is_all_or_nothing(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    for bad in ({("c1", "normal"): 0}, {("c1", "shiny"): 1}, {("c1", "normal"): 1, ("nope", "normal"): 1}):
        with pytest.raises(PipelineError):
            db.add_copies(con, me, me, bad, small_catalog_db)
    assert db.collection(con, me, me) == {}


# --- Imports (bulk add) ------------------------------------------------------------------


def test_an_import_adds_copies_and_is_recorded(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    import_id = db.save_import(con, me, me, {("c1", "normal"): 3, ("c2", "foil"): 1}, "text", 2, small_catalog_db)
    assert db.collection_finishes(con, me, me) == {"c1": {"normal": 3}, "c2": {"foil": 1}}
    [record] = db.recent_imports(con, me, me)
    assert (record.id, record.source, record.line_count, record.copies, record.added_by) == (import_id, "text", 2, 4, "me")
    assert record.undone_at is None


def test_an_import_checks_like_any_add(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    for copies, source in (({("nope", "normal"): 1}, "text"), ({("c1", "normal"): 0}, "csv"),
                           ({("c1", "normal"): 1}, "fax"), ({}, "text")):
        with pytest.raises(PipelineError):
            db.save_import(con, me, me, copies, source, 1, small_catalog_db)
    assert db.collection(con, me, me) == {}
    assert db.recent_imports(con, me, me) == []


def test_undo_removes_exactly_what_the_import_added(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    db.add_cards(con, me, me, ["c1"], small_catalog_db)  # owned before the import: stays
    import_id = db.save_import(con, me, me, {("c1", "normal"): 2, ("c2", "normal"): 2}, "csv", 2, small_catalog_db)
    db.remove_card(con, me, me, "c2", count=1)  # one imported copy already removed by hand
    assert db.undo_import(con, me, import_id) == 3  # 2 of c1, and the 1 c2 still there
    assert db.collection(con, me, me) == {"c1": 1}
    assert db.recent_imports(con, me, me)[0].undone_at is not None
    with pytest.raises(PipelineError, match="already undone"):
        db.undo_import(con, me, import_id)


def test_undo_is_refused_after_a_day(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me = db.user_id(con, "me")
    import_id = db.save_import(con, me, me, {("c1", "normal"): 1}, "text", 1, small_catalog_db)
    assert db.recent_imports(con, me, me)[0].can_undo()
    con.execute("UPDATE imports SET created_at = '2020-01-01T00:00:00+00:00'")
    assert not db.recent_imports(con, me, me)[0].can_undo()  # Settings hides its Undo button
    with pytest.raises(PipelineError, match="more than a day"):
        db.undo_import(con, me, import_id)
    assert db.collection(con, me, me) == {"c1": 1}


def test_imports_follow_sharing(con: sqlite3.Connection, small_catalog_db: Path) -> None:
    me, viewer, editor, stranger = (db.user_id(con, "me"), db.add_user(con, "viewer"),
                                    db.add_user(con, "editor"), db.add_user(con, "stranger"))
    db.share(con, me, viewer, "view")
    db.share(con, me, editor, "edit")
    with pytest.raises(PermissionDenied):
        db.save_import(con, viewer, me, {("c1", "normal"): 1}, "text", 1, small_catalog_db)
    import_id = db.save_import(con, editor, me, {("c1", "normal"): 1}, "text", 1, small_catalog_db)
    assert db.recent_imports(con, viewer, me)[0].added_by == "editor"
    with pytest.raises(PermissionDenied):
        db.undo_import(con, viewer, import_id)
    with pytest.raises(NotFound):
        db.undo_import(con, stranger, import_id)  # can't even see it: same answer as no such import
    with pytest.raises(NotFound):
        db.undo_import(con, me, 999)
    assert db.undo_import(con, editor, import_id) == 1


def test_admin_flag(tmp_path: Path) -> None:
    con = db.connect(tmp_path / "c.db")
    me = db.user_id(con, "me")
    assert not db.is_admin(con, me)
    db.set_admin(con, "me", True)
    assert db.is_admin(con, me) and db.admin_names(con) == ["me"]
    db.set_admin(con, "me", False)
    assert not db.is_admin(con, me) and db.admin_names(con) == []
    with pytest.raises(PipelineError):
        db.set_admin(con, "nobody", True)


def test_v5_database_upgrades_to_the_latest_version(tmp_path: Path) -> None:
    # Make a database exactly as version 5 of the program did.
    path = tmp_path / "v5.db"
    old = sqlite3.connect(path)
    for step in db.MIGRATIONS[:5]:
        old.executescript(step)
    old.execute("PRAGMA user_version = 5")
    old.execute("INSERT INTO users (name, created_at) VALUES ('me', 'then')")
    old.commit()
    old.close()

    con = db.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert not db.is_admin(con, db.user_id(con, "me"))


def test_upgrade_to_v9_keeps_saved_decks(tmp_path: Path) -> None:
    """v9 rebuilds saved_deck_cards (a new section in its CHECK): existing decks must survive."""
    path = tmp_path / "collection.db"
    old = sqlite3.connect(path)
    for step, sql in enumerate(db.MIGRATIONS[:8]):
        old.executescript(f"BEGIN; {sql}; PRAGMA user_version = {step + 1}; COMMIT;")
    old.execute("INSERT INTO users (id, name, created_at) VALUES (1, 'me', 'now')")
    old.execute("INSERT INTO saved_decks (id, user_id, name, created_at, updated_at) VALUES (1, 1, 'Old', 'now', 'now')")
    old.execute("INSERT INTO saved_deck_cards VALUES (1, 'main', 'c1', 3), (1, 'legend', 'c2', 1)")
    old.commit()
    old.close()
    con = db.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert sorted(con.execute("SELECT section, card_id, quantity FROM saved_deck_cards")) == [
        ("legend", "c2", 1), ("main", "c1", 3)]
    con.execute("INSERT INTO saved_deck_cards VALUES (1, 'extra_legend', 'c3', 1)")  # the new section is allowed
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []

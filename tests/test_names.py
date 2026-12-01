"""User names people choose (collection/names.py) and renaming (db.rename_user)."""

import sqlite3
from pathlib import Path

import pytest

from riftbound_card_db.collection import db, demo, names
from riftbound_card_db.errors import PipelineError


@pytest.mark.parametrize("name", ["Parker", "gkellymiller", "cassandra", "titan", "Nigeria", "grape",
                                  "dickens", "hancock", "assassin", "analyst", "Essex", "jo.b_7-x", "abc"])
def test_ordinary_names_are_allowed(name: str) -> None:
    assert names.check_user_name(f"  {name} ") == name


@pytest.mark.parametrize("name", ["ab", "a" * 21, "-dash", ".dot", "has space", "naïve", "semi;colon", ""])
def test_badly_formed_names_are_refused(name: str) -> None:
    with pytest.raises(PipelineError) as error:
        names.check_user_name(name)
    assert error.value.fix == names.RULES


@pytest.mark.parametrize("name", ["admin", "ADMIN", "you", "riftdex", "demo-ana", "Demo-x"])
def test_reserved_names_are_refused(name: str) -> None:
    with pytest.raises(PipelineError, match="reserved"):
        names.check_user_name(name)


@pytest.mark.parametrize("name", ["xxFUUUCKxx", "sh1t", "shiiithead", "big_ass", "a.s.s", "B1tch", "cum", "tit-man"])
def test_offensive_names_are_refused(name: str) -> None:
    with pytest.raises(PipelineError, match="isn't allowed"):
        names.check_user_name(name)


def test_demo_prefix_matches_demo_users() -> None:
    # demo-users --remove deletes every user with this prefix, so nobody may choose it.
    assert names.DEMO_PREFIX == demo.PREFIX


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    con = db.connect(tmp_path / "collection.db")
    db.add_user(con, "alex")
    db.add_user(con, "Sam")
    return con


def test_rename_keeps_everything_attached(con: sqlite3.Connection) -> None:
    alex, sam = db.user_id(con, "alex"), db.user_id(con, "Sam")
    db.share(con, alex, sam, "view")
    assert db.rename_user(con, alex, " Alexandra ") == "Alexandra"
    assert db.user_id(con, "Alexandra") == alex and db.find_user_id(con, "alex") is None
    assert db.can_view(con, sam, alex)  # shares are by id, so they follow the name


def test_a_taken_name_is_refused_in_any_capitals(con: sqlite3.Connection) -> None:
    alex = db.user_id(con, "alex")
    with pytest.raises(PipelineError, match="'sam' is already taken"):
        db.rename_user(con, alex, "sam")
    assert db.rename_user(con, alex, "ALEX") == "ALEX"  # your own name in other capitals is fine


def test_rename_checks_the_rules(con: sqlite3.Connection) -> None:
    with pytest.raises(PipelineError, match="reserved"):
        db.rename_user(con, db.user_id(con, "alex"), "admin")
    assert db.find_user_id(con, "alex") is not None

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "ingest_followers.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
DAY1 = FIXTURES / "followers_day1.json"
DAY2 = FIXTURES / "followers_day2.json"
PAGE1 = FIXTURES / "followers_page1.json"
PAGE2 = FIXTURES / "followers_page2.json"


def run_ingest(db, fixture, list_kind, snapshot_date):
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--file",
            str(fixture),
            "--list",
            list_kind,
            "--date",
            snapshot_date,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def table_names(conn):
    rows = conn.execute(
        """
        SELECT name FROM sqlite_master
        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
        ORDER BY name
        """
    )
    return [row[0] for row in rows]


def columns(conn, table):
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def test_ingest_creates_rows_and_reingest_is_idempotent(tmp_path):
    original = DAY1.read_bytes()
    db = tmp_path / "xtend.db"
    first = run_ingest(db, DAY1, "followers", "2026-01-01")
    assert first == {
        "snapshot_date": "2026-01-01",
        "list": "followers",
        "upserted": 3,
        "cleared": 0,
        "accounts": 3,
        "snapshots": 3,
    }

    conn = sqlite3.connect(db)
    assert table_names(conn) == [
        "accounts",
        "engagements",
        "list_members",
        "posts",
        "snapshots",
    ]
    assert columns(conn, "accounts") == [
        "id",
        "handle",
        "x_user_id",
        "follows_me",
        "i_follow",
        "i_muted",
        "i_blocked",
        "verified",
        "followers_count",
        "following_count",
        "last_post_at",
        "description",
        "last_post_checked_at",
        "first_seen",
        "last_seen",
    ]
    assert columns(conn, "snapshots") == [
        "id",
        "date",
        "account_id",
        "follows_me",
        "i_follow",
    ]
    row = conn.execute(
        """
        SELECT handle, follows_me, i_follow, verified, followers_count, following_count,
               first_seen, last_seen
        FROM accounts WHERE x_user_id = '1002'
        """
    ).fetchone()
    assert row == ("sample_user_2", 1, 0, 1, 25, 8, "2026-01-01", "2026-01-01")
    assert conn.execute("SELECT COUNT(*) FROM accounts WHERE follows_me = 1").fetchone()[0] == 3

    second = run_ingest(db, DAY1, "followers", "2026-01-01")
    assert second["accounts"] == 3
    assert second["snapshots"] == 3
    assert second["cleared"] == 0
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 3
    assert DAY1.read_bytes() == original
    conn.close()


@pytest.mark.parametrize(
    ("list_kind", "flag"),
    [("followers", "follows_me"), ("following", "i_follow")],
)
def test_account_missing_from_later_snapshot_is_not_following(tmp_path, list_kind, flag):
    original = DAY2.read_bytes()
    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, list_kind, "2026-01-01")
    later = run_ingest(db, DAY2, list_kind, "2026-01-02")
    assert later["cleared"] == 1
    assert later["upserted"] == 2
    assert later["accounts"] == 3
    assert later["snapshots"] == 6

    other = "i_follow" if flag == "follows_me" else "follows_me"
    conn = sqlite3.connect(db)
    gone = conn.execute(
        f"""
        SELECT id, {flag}, {other}, first_seen, last_seen, followers_count
        FROM accounts WHERE handle = 'sample_user_2'
        """
    ).fetchone()
    assert gone[1:] == (0, 0, "2026-01-01", "2026-01-01", 25)

    still = conn.execute(
        f"SELECT {flag}, {other}, followers_count FROM accounts WHERE handle = 'sample_user_1'"
    ).fetchone()
    assert still == (1, 0, 11)

    day1_follows_me = 1 if flag == "follows_me" else 0
    day1_i_follow = 1 if flag == "i_follow" else 0
    history = conn.execute(
        """
        SELECT date, follows_me, i_follow
        FROM snapshots WHERE account_id = ? ORDER BY date
        """,
        (gone[0],),
    ).fetchall()
    assert history == [
        ("2026-01-01", day1_follows_me, day1_i_follow),
        ("2026-01-02", 0, 0),
    ]

    again = run_ingest(db, DAY2, list_kind, "2026-01-02")
    assert again["accounts"] == 3
    assert again["snapshots"] == 6
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 6
    assert conn.execute(
        f"SELECT {flag} FROM accounts WHERE handle = 'sample_user_2'"
    ).fetchone()[0] == 0
    assert DAY2.read_bytes() == original
    conn.close()


def test_incomplete_follower_page_does_not_clear_follows_me(tmp_path):
    page1_bytes = PAGE1.read_bytes()
    page1 = json.loads(page1_bytes)
    page2 = json.loads(PAGE2.read_text(encoding="utf-8"))
    assert page1["meta"]["next_token"] == "synthetic-page-2"
    assert "next_token" not in page2["meta"]
    assert {item["id"] for item in page1["data"]} == {"1001"}
    assert {item["id"] for item in page2["data"]} == {"1002", "1003"}

    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, "followers", "2026-01-01")
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--file",
            str(PAGE1),
            "--list",
            "followers",
            "--date",
            "2026-01-02",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    conn = sqlite3.connect(db)
    rows = conn.execute(
        """
        SELECT x_user_id, follows_me, followers_count, last_seen
        FROM accounts ORDER BY x_user_id
        """
    ).fetchall()
    snapshots = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    conn.close()

    assert rows == [
        ("1001", 1, 10, "2026-01-01"),
        ("1002", 1, 25, "2026-01-01"),
        ("1003", 1, 3, "2026-01-01"),
    ], completed.stdout
    assert snapshots == 3
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "follower list is incomplete; load all pages"
    assert PAGE1.read_bytes() == page1_bytes


@pytest.mark.parametrize(
    ("list_kind", "flag"),
    [("muted", "i_muted"), ("blocked", "i_blocked")],
)
def test_account_missing_from_later_mute_or_block_list_is_cleared(tmp_path, list_kind, flag):
    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, "followers", "2026-01-01")
    marked = run_ingest(db, DAY1, list_kind, "2026-01-02")
    assert marked["list"] == list_kind
    assert marked["upserted"] == 3
    assert marked["cleared"] == 0
    later = run_ingest(db, DAY2, list_kind, "2026-01-03")
    assert later["cleared"] == 1
    assert later["upserted"] == 2

    conn = sqlite3.connect(db)
    gone = conn.execute(
        """
        SELECT follows_me, i_follow, i_muted, i_blocked
        FROM accounts WHERE handle = 'sample_user_2'
        """
    ).fetchone()
    assert gone == (1, 0, 0, 0)
    still = conn.execute(
        """
        SELECT follows_me, i_follow, i_muted, i_blocked
        FROM accounts WHERE handle = 'sample_user_1'
        """
    ).fetchone()
    if flag == "i_muted":
        assert still == (1, 0, 1, 0)
    else:
        assert still == (1, 0, 0, 1)
    conn.close()


@pytest.mark.parametrize(
    ("list_kind", "message"),
    [
        ("muted", "muted list is incomplete; load all pages"),
        ("blocked", "blocked list is incomplete; load all pages"),
    ],
)
def test_incomplete_mute_or_block_page_does_not_clear(tmp_path, list_kind, message):
    page_bytes = PAGE1.read_bytes()
    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, list_kind, "2026-01-01")
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--file",
            str(PAGE1),
            "--list",
            list_kind,
            "--date",
            "2026-01-02",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    conn = sqlite3.connect(db)
    rows = conn.execute(
        """
        SELECT x_user_id, i_muted, i_blocked
        FROM accounts ORDER BY x_user_id
        """
    ).fetchall()
    snapshots = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
    conn.close()

    assert rows == [
        ("1001", 1 if list_kind == "muted" else 0, 1 if list_kind == "blocked" else 0),
        ("1002", 1 if list_kind == "muted" else 0, 1 if list_kind == "blocked" else 0),
        ("1003", 1 if list_kind == "muted" else 0, 1 if list_kind == "blocked" else 0),
    ], completed.stdout
    assert snapshots == 3
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == message
    assert PAGE1.read_bytes() == page_bytes


def run_members(db, fixture, list_kind, list_id, snapshot_date):
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--file",
            str(fixture),
            "--list",
            list_kind,
            "--list-id",
            list_id,
            "--date",
            snapshot_date,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def test_protected_lists_clear_only_their_own_members(tmp_path):
    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, "following", "2026-01-01")
    first = run_members(db, DAY1, "protected", "synthetic-protected-a", "2026-01-02")
    assert first["list"] == "protected"
    assert first["list_id"] == "synthetic-protected-a"
    assert first["upserted"] == 3
    assert first["cleared"] == 0
    run_members(db, DAY2, "protected", "synthetic-protected-b", "2026-01-03")
    cleared = run_members(db, DAY2, "protected", "synthetic-protected-a", "2026-01-04")
    assert cleared["cleared"] == 1

    conn = sqlite3.connect(db)
    members = conn.execute(
        """
        SELECT list_members.list_id, accounts.x_user_id
        FROM list_members
        JOIN accounts ON accounts.id = list_members.account_id
        ORDER BY list_members.list_id, accounts.x_user_id
        """
    ).fetchall()
    flags = conn.execute(
        """
        SELECT x_user_id, follows_me, i_follow, i_muted, i_blocked
        FROM accounts WHERE x_user_id = '1002'
        """
    ).fetchone()
    conn.close()
    assert members == [
        ("synthetic-protected-a", "1001"),
        ("synthetic-protected-a", "1003"),
        ("synthetic-protected-b", "1001"),
        ("synthetic-protected-b", "1003"),
    ]
    assert flags == ("1002", 0, 1, 0, 0)


def test_dormant_list_does_not_change_follow_flags(tmp_path):
    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, "following", "2026-01-01")
    marked = run_members(db, DAY2, "dormant", "synthetic-dormant", "2026-01-02")
    assert marked["upserted"] == 2
    assert marked["cleared"] == 0
    again = run_members(db, DAY2, "dormant", "synthetic-dormant", "2026-01-02")
    assert again["cleared"] == 0
    assert again["snapshots"] == marked["snapshots"]

    conn = sqlite3.connect(db)
    rows = conn.execute(
        """
        SELECT accounts.x_user_id, accounts.i_follow, list_members.list_id
        FROM accounts
        LEFT JOIN list_members ON list_members.account_id = accounts.id
        ORDER BY accounts.x_user_id
        """
    ).fetchall()
    conn.close()
    assert rows == [
        ("1001", 1, "synthetic-dormant"),
        ("1002", 1, None),
        ("1003", 1, "synthetic-dormant"),
    ]


def test_incomplete_protected_page_does_not_clear_members(tmp_path):
    db = tmp_path / "xtend.db"
    run_members(db, DAY1, "protected", "synthetic-protected-a", "2026-01-01")
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--file",
            str(PAGE1),
            "--list",
            "protected",
            "--list-id",
            "synthetic-protected-a",
            "--date",
            "2026-01-02",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    conn = sqlite3.connect(db)
    count = conn.execute("SELECT COUNT(*) FROM list_members").fetchone()[0]
    conn.close()
    assert count == 3
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "protected list is incomplete; load all pages"


def test_list_id_is_rejected_on_a_follow_list(tmp_path):
    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, "followers", "2026-01-01")
    before = db.read_bytes()
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--file",
            str(DAY2),
            "--list",
            "followers",
            "--list-id",
            "synthetic-protected-a",
            "--date",
            "2026-01-02",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    assert "--list-id" in completed.stderr
    assert db.read_bytes() == before

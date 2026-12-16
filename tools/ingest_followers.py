#!/usr/bin/env python3
"""Load a saved X API v2 followers, following, mute, block, or list response into the SQLite store."""

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"
LIST_FLAGS = {
    "followers": "follows_me",
    "following": "i_follow",
    "muted": "i_muted",
    "blocked": "i_blocked",
}
INCOMPLETE_LIST = {
    "followers": "follower",
    "following": "following",
    "muted": "muted",
    "blocked": "blocked",
    "protected": "protected",
    "dormant": "dormant",
}
MEMBER_LISTS = ("protected", "dormant")
ACCOUNT_FLAGS = ("follows_me", "i_follow", "i_muted", "i_blocked")


def as_count(value, where):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where} must be an integer")
    return value


def parse_user(item, index):
    where = f"data[{index}]"
    if not isinstance(item, dict):
        raise ValueError(f"{where} is not an object")
    user_id = item.get("id")
    username = item.get("username")
    if user_id is None or not isinstance(username, str) or username == "":
        raise ValueError(f"{where} needs id and username")
    metrics = item.get("public_metrics") or {}
    if not isinstance(metrics, dict):
        raise ValueError(f"{where}.public_metrics must be an object")
    last_post_at = item.get("last_post_at")
    if last_post_at is not None and not isinstance(last_post_at, str):
        raise ValueError(f"{where}.last_post_at must be a string")
    if "description" not in item or item["description"] is None:
        description = None
    elif isinstance(item["description"], str):
        description = item["description"]
    else:
        raise ValueError(f"{where}.description must be a string")
    return {
        "x_user_id": str(user_id),
        "handle": username,
        "verified": 1 if item.get("verified") is True else 0,
        "followers_count": as_count(
            metrics.get("followers_count"), f"{where}.followers_count"
        ),
        "following_count": as_count(
            metrics.get("following_count"), f"{where}.following_count"
        ),
        "last_post_at": last_post_at,
        "description": description,
    }


def read_users(path, list_kind):
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"file not found: {file_path}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {file_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("JSON root must be an object")
    meta = payload.get("meta")
    if isinstance(meta, dict) and meta.get("next_token"):
        name = INCOMPLETE_LIST.get(list_kind, "user")
        raise ValueError(f"{name} list is incomplete; load all pages")
    if "data" not in payload:
        if isinstance(meta, dict) and meta.get("result_count") == 0:
            return []
        raise ValueError("JSON has no data array")
    data = payload["data"]
    if data is None:
        if isinstance(meta, dict) and meta.get("result_count") == 0:
            return []
        raise ValueError("JSON data is empty")
    if not isinstance(data, list):
        raise ValueError("JSON data must be an array")
    return [parse_user(item, index) for index, item in enumerate(data)]


def add_account_column(conn, definition):
    name = definition.split()[0]
    present = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
    if name in present:
        return
    conn.execute(f"ALTER TABLE accounts ADD COLUMN {definition}")


def add_account_flag(conn, name):
    present = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
    if name in present:
        return
    conn.execute(
        f"""
        ALTER TABLE accounts ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0
        CHECK ({name} IN (0, 1))
        """
    )


def apply_schema(conn):
    if not SCHEMA_PATH.is_file():
        raise ValueError(f"schema not found: {SCHEMA_PATH}")
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    names = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    if "reference_type" not in names:
        conn.execute(
            """
            ALTER TABLE posts ADD COLUMN reference_type TEXT
            CHECK (reference_type IN ('reply', 'quote', 'none'))
            """
        )
    add_account_flag(conn, "i_muted")
    add_account_flag(conn, "i_blocked")
    add_account_column(conn, "description TEXT")
    add_account_column(conn, "last_post_checked_at TEXT")


def connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    apply_schema(conn)
    return conn


def dedupe_users(users):
    by_id = {}
    for user in users:
        by_id[user["x_user_id"]] = user
    return list(by_id.values())


def upsert_account(conn, user, flag, snapshot_date):
    flags = {name: 1 if name == flag else 0 for name in ACCOUNT_FLAGS}
    conn.execute(
        f"""
        INSERT INTO accounts (
            handle, x_user_id, follows_me, i_follow, i_muted, i_blocked, verified,
            followers_count, following_count, last_post_at, description,
            first_seen, last_seen
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (x_user_id) DO UPDATE SET
            handle = excluded.handle,
            {flag} = 1,
            verified = excluded.verified,
            followers_count = COALESCE(excluded.followers_count, accounts.followers_count),
            following_count = COALESCE(excluded.following_count, accounts.following_count),
            last_post_at = COALESCE(excluded.last_post_at, accounts.last_post_at),
            description = COALESCE(excluded.description, accounts.description),
            last_seen = excluded.last_seen
        """,
        (
            user["handle"],
            user["x_user_id"],
            flags["follows_me"],
            flags["i_follow"],
            flags["i_muted"],
            flags["i_blocked"],
            user["verified"],
            user["followers_count"],
            user["following_count"],
            user["last_post_at"],
            user["description"],
            snapshot_date,
            snapshot_date,
        ),
    )


def write_snapshot(conn, account_id, snapshot_date):
    row = conn.execute(
        "SELECT follows_me, i_follow FROM accounts WHERE id = ?",
        (account_id,),
    ).fetchone()
    conn.execute(
        """
        INSERT INTO snapshots (date, account_id, follows_me, i_follow)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (date, account_id) DO UPDATE SET
            follows_me = excluded.follows_me,
            i_follow = excluded.i_follow
        """,
        (snapshot_date, account_id, row["follows_me"], row["i_follow"]),
    )


def upsert_member_account(conn, user, snapshot_date):
    conn.execute(
        """
        INSERT INTO accounts (
            handle, x_user_id, follows_me, i_follow, i_muted, i_blocked, verified,
            followers_count, following_count, last_post_at, description,
            first_seen, last_seen
        ) VALUES (?, ?, 0, 0, 0, 0, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (x_user_id) DO UPDATE SET
            handle = excluded.handle,
            followers_count = COALESCE(excluded.followers_count, accounts.followers_count),
            following_count = COALESCE(excluded.following_count, accounts.following_count),
            last_post_at = COALESCE(excluded.last_post_at, accounts.last_post_at),
            description = COALESCE(excluded.description, accounts.description),
            last_seen = excluded.last_seen
        """,
        (
            user["handle"],
            user["x_user_id"],
            user["verified"],
            user["followers_count"],
            user["following_count"],
            user["last_post_at"],
            user["description"],
            snapshot_date,
            snapshot_date,
        ),
    )


def ingest_members(conn, users, list_kind, snapshot_date, list_id):
    users = dedupe_users(users)
    with conn:
        conn.execute("DROP TABLE IF EXISTS ingest_ids")
        conn.execute("CREATE TEMP TABLE ingest_ids (x_user_id TEXT PRIMARY KEY)")
        conn.executemany(
            "INSERT INTO ingest_ids (x_user_id) VALUES (?)",
            [(user["x_user_id"],) for user in users],
        )
        for user in users:
            upsert_member_account(conn, user, snapshot_date)
        present_ids = [
            row["id"]
            for row in conn.execute(
                """
                SELECT accounts.id
                FROM accounts
                JOIN ingest_ids ON ingest_ids.x_user_id = accounts.x_user_id
                """
            )
        ]
        cleared_ids = [
            row["account_id"]
            for row in conn.execute(
                """
                SELECT list_members.account_id
                FROM list_members
                WHERE list_id = ?
                  AND account_id NOT IN (
                      SELECT accounts.id
                      FROM accounts
                      JOIN ingest_ids ON ingest_ids.x_user_id = accounts.x_user_id
                  )
                """,
                (list_id,),
            )
        ]
        conn.execute(
            """
            DELETE FROM list_members
            WHERE list_id = ?
              AND account_id NOT IN (
                  SELECT accounts.id
                  FROM accounts
                  JOIN ingest_ids ON ingest_ids.x_user_id = accounts.x_user_id
              )
            """,
            (list_id,),
        )
        conn.execute(
            """
            INSERT INTO list_members (list_id, account_id)
            SELECT ?, accounts.id
            FROM accounts
            JOIN ingest_ids ON ingest_ids.x_user_id = accounts.x_user_id
            WHERE NOT EXISTS (
                SELECT 1 FROM list_members
                WHERE list_members.list_id = ?
                  AND list_members.account_id = accounts.id
            )
            """,
            (list_id, list_id),
        )
        for account_id in present_ids + cleared_ids:
            write_snapshot(conn, account_id, snapshot_date)
        conn.execute("DROP TABLE ingest_ids")
        account_count = conn.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()["n"]
        snapshot_count = conn.execute("SELECT COUNT(*) AS n FROM snapshots").fetchone()["n"]
    return {
        "snapshot_date": snapshot_date,
        "list": list_kind,
        "list_id": list_id,
        "upserted": len(users),
        "cleared": len(cleared_ids),
        "accounts": account_count,
        "snapshots": snapshot_count,
    }


def ingest(conn, users, list_kind, snapshot_date, list_id=None):
    if list_kind in MEMBER_LISTS:
        if not list_id:
            raise ValueError("--list-id is required for protected and dormant lists")
        return ingest_members(conn, users, list_kind, snapshot_date, list_id)
    if list_id:
        raise ValueError("--list-id is only used with protected and dormant lists")
    if list_kind not in LIST_FLAGS:
        raise ValueError("list must be followers, following, muted, blocked, protected, or dormant")
    flag = LIST_FLAGS[list_kind]
    users = dedupe_users(users)
    with conn:
        conn.execute("DROP TABLE IF EXISTS ingest_ids")
        conn.execute("CREATE TEMP TABLE ingest_ids (x_user_id TEXT PRIMARY KEY)")
        conn.executemany(
            "INSERT INTO ingest_ids (x_user_id) VALUES (?)",
            [(user["x_user_id"],) for user in users],
        )
        for user in users:
            upsert_account(conn, user, flag, snapshot_date)
        present_ids = [
            row["id"]
            for row in conn.execute(
                """
                SELECT accounts.id
                FROM accounts
                JOIN ingest_ids ON ingest_ids.x_user_id = accounts.x_user_id
                """
            )
        ]
        cleared_ids = [
            row["id"]
            for row in conn.execute(
                f"""
                SELECT id FROM accounts
                WHERE {flag} = 1
                  AND x_user_id NOT IN (SELECT x_user_id FROM ingest_ids)
                """
            )
        ]
        conn.execute(
            f"""
            UPDATE accounts
            SET {flag} = 0
            WHERE {flag} = 1
              AND x_user_id NOT IN (SELECT x_user_id FROM ingest_ids)
            """
        )
        for account_id in present_ids + cleared_ids:
            write_snapshot(conn, account_id, snapshot_date)
        conn.execute("DROP TABLE ingest_ids")
        account_count = conn.execute("SELECT COUNT(*) AS n FROM accounts").fetchone()["n"]
        snapshot_count = conn.execute("SELECT COUNT(*) AS n FROM snapshots").fetchone()["n"]
    return {
        "snapshot_date": snapshot_date,
        "list": list_kind,
        "upserted": len(users),
        "cleared": len(cleared_ids),
        "accounts": account_count,
        "snapshots": snapshot_count,
    }


def snapshot_date_from_arg(value):
    if value is None:
        return datetime.now(timezone.utc).date().isoformat()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError("--date must be YYYY-MM-DD") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Load a saved X API v2 followers, following, mute, block, or list response into the SQLite store."
        )
    )
    parser.add_argument("--db", required=True, help="SQLite database file to create or update")
    parser.add_argument("--file", required=True, help="Path to the raw JSON response (read only)")
    parser.add_argument(
        "--list",
        required=True,
        choices=tuple(LIST_FLAGS) + MEMBER_LISTS,
        help=(
            "followers updates follows_me; following updates i_follow; "
            "muted updates i_muted; blocked updates i_blocked; "
            "protected or dormant records list membership"
        ),
    )
    parser.add_argument(
        "--list-id",
        help="Required for protected and dormant. The id from the local config.",
    )
    parser.add_argument("--date", help="Snapshot date YYYY-MM-DD (default: today UTC)")
    args = parser.parse_args(argv)
    try:
        snapshot_date = snapshot_date_from_arg(args.date)
        if args.list in MEMBER_LISTS:
            if not args.list_id:
                raise ValueError("--list-id is required for protected and dormant lists")
        elif args.list_id:
            raise ValueError("--list-id is only used with protected and dormant lists")
        users = read_users(args.file, args.list)
        conn = connect(args.db)
        try:
            summary = ingest(conn, users, args.list, snapshot_date, args.list_id)
        finally:
            conn.close()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())

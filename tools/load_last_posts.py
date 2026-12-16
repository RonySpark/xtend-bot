#!/usr/bin/env python3
"""Store last_post_at for followed accounts from a local file or posts already ingested."""

import argparse
import csv
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

from ingest_followers import apply_schema
from unfollow_candidates import parse_day, parse_utc_date, tie_key


def require_timestamp(value, where):
    if not isinstance(value, str):
        raise ValueError(f"{where} must be an ISO 8601 UTC timestamp or YYYY-MM-DD")
    try:
        parse_utc_date(value)
    except ValueError as exc:
        raise ValueError(
            f"{where} must be an ISO 8601 UTC timestamp or YYYY-MM-DD"
        ) from exc
    return value


def index_rows(rows):
    by_id = {}
    by_handle = {}
    for record in rows:
        if record["x_user_id"]:
            by_id[record["x_user_id"]] = record
        if record["handle"]:
            by_handle[record["handle"].casefold()] = record
    return {"by_id": by_id, "by_handle": by_handle}


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"{path} needs a header")
        fields = [name.strip() for name in reader.fieldnames]
        id_field = "x_user_id" if "x_user_id" in fields else "id" if "id" in fields else None
        handle_field = (
            "handle" if "handle" in fields else "username" if "username" in fields else None
        )
        if "last_post_at" not in fields or (id_field is None and handle_field is None):
            raise ValueError(f"{path} needs last_post_at and x_user_id or handle")
        rows = []
        for index, record in enumerate(reader, start=2):
            user_id = (record.get(id_field) or "").strip() if id_field else ""
            username = (record.get(handle_field) or "").strip() if handle_field else ""
            if user_id == "" and username == "":
                raise ValueError(f"row {index} needs x_user_id or handle")
            raw_last = record.get("last_post_at")
            last_post = None
            if raw_last is not None and raw_last.strip() != "":
                last_post = require_timestamp(raw_last.strip(), f"row {index} last_post_at")
            description = record.get("description")
            if description is not None and description.strip() == "":
                description = None
            rows.append(
                {
                    "x_user_id": user_id or None,
                    "handle": username or None,
                    "last_post_at": last_post,
                    "description": description,
                }
            )
    return index_rows(rows)


def read_json(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("JSON root must be an object")
    data = payload.get("data")
    if data is None:
        meta = payload.get("meta")
        if isinstance(meta, dict) and meta.get("result_count") == 0:
            return index_rows([])
        raise ValueError("JSON has no data array")
    if not isinstance(data, list):
        raise ValueError("JSON data must be an array")
    rows = []
    for index, item in enumerate(data):
        where = f"data[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where} is not an object")
        user_id = item.get("id")
        username = item.get("username")
        if user_id is None and (not isinstance(username, str) or username == ""):
            raise ValueError(f"{where} needs id or username")
        last_post = item.get("last_post_at")
        if last_post is not None:
            last_post = require_timestamp(last_post, f"{where}.last_post_at")
        description = item.get("description") if "description" in item else None
        if description is not None and not isinstance(description, str):
            raise ValueError(f"{where}.description must be a string")
        rows.append(
            {
                "x_user_id": None if user_id is None else str(user_id),
                "handle": username if isinstance(username, str) and username else None,
                "last_post_at": last_post,
                "description": description,
            }
        )
    return index_rows(rows)


def read_last_posts(path):
    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError(f"file not found: {file_path}")
    if file_path.suffix.casefold() == ".csv":
        return read_csv(file_path)
    return read_json(file_path)


def lookup(index, account):
    found = index["by_id"].get(account["x_user_id"])
    if found is not None:
        return found
    return index["by_handle"].get(account["handle"].casefold())


def checked_day(value, user_id):
    if value is None or value == "":
        return None
    try:
        return parse_utc_date(value)
    except ValueError as exc:
        raise ValueError(
            f"bad timestamp: accounts.last_post_checked_at for {user_id} value {value!r}"
        ) from exc


def is_fresh(checked, as_of, fresh_days):
    if checked is None:
        return False
    return (as_of - checked).days < fresh_days


def queue_key(account):
    tie = tie_key(account["x_user_id"], account["handle"])
    if account["checked"] is None:
        return (0, date.min, tie)
    return (1, account["checked"], tie)


def posts_by_account(conn, account_ids):
    if not account_ids:
        return {}
    marks = ",".join("?" for _ in account_ids)
    found = {}
    for record in conn.execute(
        f"""
        SELECT account_id, created_at
        FROM posts
        WHERE account_id IN ({marks})
        """,
        tuple(account_ids),
    ):
        try:
            parse_utc_date(record["created_at"])
        except ValueError:
            continue
        current = found.get(record["account_id"])
        if current is None or record["created_at"] > current:
            found[record["account_id"]] = record["created_at"]
    return found


def connect(db_path):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    apply_schema(conn)
    return conn


def load(conn, index, as_of, limit, fresh_days):
    followed = []
    for record in conn.execute(
        """
        SELECT id, handle, x_user_id, i_follow, last_post_at, last_post_checked_at
        FROM accounts
        WHERE i_follow = 1
        """
    ):
        followed.append(
            {
                "id": record["id"],
                "handle": record["handle"],
                "x_user_id": record["x_user_id"],
                "last_post_at": record["last_post_at"],
                "checked": checked_day(record["last_post_checked_at"], record["x_user_id"]),
            }
        )
    stale = [account for account in followed if not is_fresh(account["checked"], as_of, fresh_days)]
    stale.sort(key=queue_key)
    batch = stale[:limit]
    post_dates = posts_by_account(conn, [account["id"] for account in batch])
    with conn:
        for account in batch:
            found = lookup(index, account)
            new_last = account["last_post_at"]
            description = None
            if found is not None and found["last_post_at"]:
                new_last = found["last_post_at"]
            elif account["id"] in post_dates:
                new_last = post_dates[account["id"]]
            if found is not None and found["description"] is not None:
                description = found["description"]
            conn.execute(
                """
                UPDATE accounts
                SET last_post_at = ?,
                    description = COALESCE(?, description),
                    last_post_checked_at = ?
                WHERE id = ?
                """,
                (new_last, description, as_of.isoformat(), account["id"]),
            )
    with_date = 0
    for account in batch:
        found = lookup(index, account)
        if (found is not None and found["last_post_at"]) or account["id"] in post_dates or account["last_post_at"]:
            with_date += 1
    return {
        "date": as_of.isoformat(),
        "limit": limit,
        "fresh_days": fresh_days,
        "checked": len(batch),
        "skipped_fresh": len(followed) - len(stale),
        "remaining": len(stale) - len(batch),
        "with_last_post": with_date,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Store last_post_at for followed accounts from a local JSON or CSV file, "
            "or from posts already in the store. Does not call the network."
        )
    )
    parser.add_argument("--db", required=True, help="SQLite database file to create or update")
    parser.add_argument("--file", help="Local JSON or CSV file of last post dates")
    parser.add_argument("--date", help="Check date YYYY-MM-DD (default: today UTC)")
    parser.add_argument("--limit", required=True, type=int, help="Followed accounts to check this run")
    parser.add_argument(
        "--fresh-days",
        type=int,
        default=7,
        help="Skip accounts checked more recently than this many days (default: 7)",
    )
    args = parser.parse_args(argv)
    try:
        if args.limit < 1:
            raise ValueError("--limit must be a positive integer")
        if args.fresh_days < 0:
            raise ValueError("--fresh-days must be zero or more")
        as_of = parse_day(args.date, "--date")
        index = read_last_posts(args.file) if args.file else index_rows([])
        conn = connect(args.db)
        try:
            summary = load(conn, index, as_of, args.limit, args.fresh_days)
        finally:
            conn.close()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())

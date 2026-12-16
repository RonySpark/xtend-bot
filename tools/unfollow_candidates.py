#!/usr/bin/env python3
"""Print unfollow candidate rounds. The database is not changed."""

import argparse
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TWO_YEAR_DAYS = 730
ONE_YEAR_DAYS = 365
HALF_YEAR_DAYS = 182
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LOOK_WORDS = re.compile(r"\b(?:tesla|spacex|xai)\b", re.IGNORECASE)
GROUP_ORDER = ("silence", "no_follow_back", "dormant")
CONFIG_KEYS = (
    "protected_list_ids",
    "dormant_list_id",
    "never_suggest",
    "big_account_followers",
    "daily_cap",
    "round_size",
)


def parse_utc_date(value):
    if not isinstance(value, str) or value == "":
        raise ValueError("bad timestamp")
    if DATE_RE.fullmatch(value):
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValueError("bad timestamp") from exc
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("bad timestamp") from exc
    if parsed.utcoffset() != timedelta(0):
        raise ValueError("bad timestamp")
    return parsed.astimezone(timezone.utc).date()


def parse_day(value, label):
    if value is None:
        return datetime.now(timezone.utc).date()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"{label} must be YYYY-MM-DD") from exc


def days_since(value, as_of):
    if value is None or value == "":
        return None
    return (as_of - parse_utc_date(value)).days


def silence_bucket(days):
    if days is None:
        return None
    if days >= TWO_YEAR_DAYS:
        return "2y+"
    if days >= ONE_YEAR_DAYS:
        return "1-2y"
    if days >= HALF_YEAR_DAYS:
        return "6-12m"
    return None


def needs_look(description):
    if not description:
        return False
    return LOOK_WORDS.search(description) is not None


def extra_hold_flags(account):
    """Later manual keep marks (useful content, thriving founders) return keep:* here."""
    return []


def is_held(flags):
    return any(
        flag == "needs_look" or flag == "unknown_followers" or flag.startswith("keep:")
        for flag in flags
    )


def tie_key(user_id, handle):
    text = str(user_id)
    if text.isdigit():
        return (0, int(text), handle)
    return (1, text, handle)


def load_config(path):
    file_path = Path(path)
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"config not found: {file_path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {file_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("config root must be an object")
    for key in CONFIG_KEYS:
        if key not in payload:
            raise ValueError(f"config missing {key}")
    protected = payload["protected_list_ids"]
    if (
        not isinstance(protected, list)
        or not all(isinstance(item, str) and item != "" for item in protected)
    ):
        raise ValueError("protected_list_ids must be a list of strings")
    dormant = payload["dormant_list_id"]
    if not isinstance(dormant, str) or dormant == "":
        raise ValueError("dormant_list_id must be a string")
    never = payload["never_suggest"]
    if (
        not isinstance(never, list)
        or not all(isinstance(item, str) and item != "" for item in never)
    ):
        raise ValueError("never_suggest must be a list of strings")
    big = payload["big_account_followers"]
    cap = payload["daily_cap"]
    size = payload["round_size"]
    if isinstance(big, bool) or not isinstance(big, int) or big < 0:
        raise ValueError("big_account_followers must be an integer")
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
        raise ValueError("daily_cap must be an integer")
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise ValueError("round_size must be an integer")
    return {
        "protected_list_ids": protected,
        "dormant_list_id": dormant,
        "never_suggest": never,
        "big_account_followers": big,
        "daily_cap": cap,
        "round_size": size,
    }


def account_flags(account, dormant_ids):
    flags = []
    if needs_look(account.get("description")):
        flags.append("needs_look")
    flags.extend(extra_hold_flags(account))
    if str(account["x_user_id"]) in dormant_ids:
        flags.append("dormant")
    return flags


def classify(account, protected_ids, dormant_ids, config, as_of):
    if account.get("i_follow") != 1:
        return None
    user_id = str(account["x_user_id"])
    if user_id in protected_ids:
        return None
    followers = account.get("followers_count")
    if followers is not None and followers >= config["big_account_followers"]:
        return None
    if account.get("i_muted") == 1 or account.get("i_blocked") == 1:
        return None
    handle = account["handle"]
    banned = {item.casefold() for item in config["never_suggest"]}
    if handle.casefold() in banned:
        return None
    try:
        age = days_since(account.get("last_post_at"), as_of)
    except ValueError as exc:
        raise ValueError(
            "bad timestamp: accounts.last_post_at for "
            f"{user_id} value {account.get('last_post_at')!r}"
        ) from exc
    bucket = silence_bucket(age)
    if bucket is not None:
        group = "silence"
        label = bucket
    elif account.get("follows_me") == 0:
        group = "no_follow_back"
        label = "no_follow_back"
    elif user_id in dormant_ids:
        group = "dormant"
        label = "dormant"
    else:
        return None
    last_post = ""
    if account.get("last_post_at"):
        last_post = parse_utc_date(account["last_post_at"]).isoformat()
    if account.get("follows_me") == 1:
        follows_back = "yes"
    elif account.get("follows_me") == 0:
        follows_back = "no"
    else:
        follows_back = "unknown"
    flags = account_flags(account, dormant_ids)
    if followers is None:
        flags.append("unknown_followers")
    return {
        "x_user_id": user_id,
        "handle": handle,
        "profile": "https://x.com/" + handle,
        "bucket": label,
        "group": group,
        "last_post": last_post,
        "followers": "" if followers is None else str(followers),
        "follows_back": follows_back,
        "flags": flags,
        "held": is_held(flags),
        "days": age,
        "tie": tie_key(user_id, handle),
    }


def sort_key(item):
    if item["days"] is None:
        return (GROUP_ORDER.index(item["group"]), 1, 0, item["tie"])
    return (GROUP_ORDER.index(item["group"]), 0, -item["days"], item["tie"])


def build_report(rows, protected_ids, dormant_ids, config, as_of):
    protected = {str(item) for item in protected_ids}
    dormant = {str(item) for item in dormant_ids}
    items = []
    for account in rows:
        item = classify(account, protected, dormant, config, as_of)
        if item is not None:
            items.append(item)
    items.sort(key=sort_key)
    grouped = {name: [] for name in GROUP_ORDER}
    held = []
    for item in items:
        if item["held"]:
            held.append(item)
            continue
        grouped[item["group"]].append(item)
    rounds = []
    left = config["daily_cap"]
    size = config["round_size"]
    for name in GROUP_ORDER:
        pool = grouped[name]
        if left <= 0 or not pool:
            continue
        chosen = pool[:left]
        left -= len(chosen)
        start = 0
        while start < len(chosen):
            rounds.append(chosen[start : start + size])
            start += size
    return {
        "rounds": rounds,
        "held": held,
        "picked": sum(len(chunk) for chunk in rounds),
    }


def cell(value):
    chars = []
    for char in str(value):
        if char == "|":
            chars.append("\\|")
        elif char == "\n":
            chars.append(" ")
        else:
            chars.append(char)
    return "".join(chars)


def render_table(items):
    lines = [
        "| handle | profile | bucket | last_post | followers | follows_back | flags |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in items:
        parts = (
            item["handle"],
            item["profile"],
            item["bucket"],
            item["last_post"],
            item["followers"],
            item["follows_back"],
            " ".join(item["flags"]),
        )
        lines.append("| " + " | ".join(cell(part) for part in parts) + " |")
    return "\n".join(lines)


def render(report, as_of, config):
    lines = [
        "# Unfollow candidates",
        "",
        f"as_of: {as_of.isoformat()}",
        f"cap: {config['daily_cap']}",
        f"round_size: {config['round_size']}",
        f"picked: {report['picked']}",
        "",
    ]
    if not report["rounds"] and not report["held"]:
        lines.append("No candidates.")
        lines.append("")
        return "\n".join(lines)
    for index, chunk in enumerate(report["rounds"], 1):
        lines.append(f"## Round {index}")
        lines.append("")
        lines.append(render_table(chunk))
        lines.append("")
    if report["held"]:
        lines.append("## Needs your look")
        lines.append("")
        lines.append("Shown and not placed in a round.")
        lines.append("")
        lines.append(render_table(report["held"]))
        lines.append("")
    return "\n".join(lines)


def open_readonly(path):
    file_path = Path(path)
    if not file_path.is_file():
        raise ValueError(f"database not found: {file_path}")
    conn = sqlite3.connect(file_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def table_names(conn):
    return {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }


def read_accounts(conn):
    names = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
    required = (
        "handle",
        "x_user_id",
        "follows_me",
        "i_follow",
        "i_muted",
        "i_blocked",
        "followers_count",
        "last_post_at",
        "description",
    )
    for column in required:
        if column not in names:
            raise ValueError(f"missing column: accounts.{column}")
    if "list_members" not in table_names(conn):
        raise ValueError("missing table: list_members")
    rows = []
    for record in conn.execute(
        """
        SELECT handle, x_user_id, follows_me, i_follow, i_muted, i_blocked,
               followers_count, last_post_at, description
        FROM accounts
        """
    ):
        rows.append({key: record[key] for key in record.keys()})
    return rows


def imported_list_ids(conn, list_ids):
    if not list_ids:
        return set()
    marks = ",".join("?" for _ in list_ids)
    return {
        record["list_id"]
        for record in conn.execute(
            f"""
            SELECT DISTINCT list_id
            FROM list_members
            WHERE list_id IN ({marks})
            """,
            tuple(list_ids),
        )
    }


def require_imported_lists(conn, config, db_path):
    wanted = [(list_id, "protected") for list_id in config["protected_list_ids"]]
    wanted.append((config["dormant_list_id"], "dormant"))
    present = imported_list_ids(conn, [list_id for list_id, _kind in wanted])
    lines = []
    seen = set()
    for list_id, kind in wanted:
        if list_id in seen:
            continue
        seen.add(list_id)
        if list_id in present:
            continue
        lines.append(
            f"{kind} list {list_id} has no members in the store; "
            "import it with: python tools/ingest_followers.py "
            f"--db {db_path} --file FILE --list {kind} --list-id {list_id}"
        )
    if lines:
        raise ValueError("\n".join(lines))


def member_ids(conn, list_ids):
    if not list_ids:
        return set()
    marks = ",".join("?" for _ in list_ids)
    return {
        record["x_user_id"]
        for record in conn.execute(
            f"""
            SELECT accounts.x_user_id
            FROM list_members
            JOIN accounts ON accounts.id = list_members.account_id
            WHERE list_members.list_id IN ({marks})
            """,
            tuple(list_ids),
        )
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Print unfollow candidate rounds. The database is not changed."
    )
    parser.add_argument("--db", required=True, help="SQLite database file to read")
    parser.add_argument("--config", required=True, help="Local config JSON")
    parser.add_argument("--as-of", help="Ranking date YYYY-MM-DD (default: today UTC)")
    args = parser.parse_args(argv)
    try:
        as_of = parse_day(args.as_of, "--as-of")
        config = load_config(args.config)
        conn = open_readonly(args.db)
        try:
            rows = read_accounts(conn)
            require_imported_lists(conn, config, args.db)
            protected = member_ids(conn, config["protected_list_ids"])
            dormant = member_ids(conn, [config["dormant_list_id"]])
        finally:
            conn.close()
        report = build_report(rows, protected, dormant, config, as_of)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        print(f"database is not readable: {exc}", file=sys.stderr)
        return 1
    print(render(report, as_of, config), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())

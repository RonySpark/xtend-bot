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
GROUP_ORDER = ("silence", "no_follow_back", "dormant")
EASY_GROUP_ORDER = ("no_follow_back", "silence", "dormant")
SILENCE_BUCKETS = {"2y+": 0, "1-2y": 1, "6-12m": 2}
DECISION_LISTS = ("unfollowed", "keep", "kept", "parked", "dormant_friends")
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


def word_match(description, term):
    if not isinstance(term, str) or term == "":
        return False
    return re.search(r"\b" + re.escape(term) + r"\b", description, re.IGNORECASE) is not None


def look_lists(config):
    if not config:
        return [], [], []
    return (
        config.get("needs_look_keywords") or [],
        config.get("needs_look_patterns") or [],
        config.get("needs_look_pairs") or [],
    )


def needs_look(description, config=None):
    if not description:
        return False
    keywords, patterns, pairs = look_lists(config)
    for keyword in keywords:
        if word_match(description, keyword):
            return True
    for pattern in patterns:
        compiled = pattern if hasattr(pattern, "search") else re.compile(pattern, re.IGNORECASE)
        if compiled.search(description) is not None:
            return True
    for pair in pairs:
        pair_keywords = pair.get("keywords") or []
        roles = pair.get("roles") or []
        if any(word_match(description, keyword) for keyword in pair_keywords) and any(
            word_match(description, role) for role in roles
        ):
            return True
    return False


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
    keywords = payload.get("needs_look_keywords", [])
    patterns = payload.get("needs_look_patterns", [])
    pairs = payload.get("needs_look_pairs", [])
    if (
        not isinstance(keywords, list)
        or not all(isinstance(item, str) and item != "" for item in keywords)
    ):
        raise ValueError("needs_look_keywords must be a list of strings")
    if (
        not isinstance(patterns, list)
        or not all(isinstance(item, str) and item != "" for item in patterns)
    ):
        raise ValueError("needs_look_patterns must be a list of strings")
    compiled = []
    for index, pattern in enumerate(patterns):
        try:
            compiled.append(re.compile(pattern, re.IGNORECASE))
        except re.error as exc:
            raise ValueError(f"needs_look_patterns[{index}] is not a valid regex") from exc
    if not isinstance(pairs, list):
        raise ValueError("needs_look_pairs must be a list")
    clean_pairs = []
    for index, pair in enumerate(pairs):
        if not isinstance(pair, dict):
            raise ValueError(f"needs_look_pairs[{index}] must be an object")
        pair_keywords = pair.get("keywords")
        roles = pair.get("roles")
        if (
            not isinstance(pair_keywords, list)
            or not pair_keywords
            or not all(isinstance(item, str) and item != "" for item in pair_keywords)
        ):
            raise ValueError(f"needs_look_pairs[{index}].keywords must be a list of strings")
        if (
            not isinstance(roles, list)
            or not roles
            or not all(isinstance(item, str) and item != "" for item in roles)
        ):
            raise ValueError(f"needs_look_pairs[{index}].roles must be a list of strings")
        clean_pairs.append({"keywords": pair_keywords, "roles": roles})
    return {
        "protected_list_ids": protected,
        "dormant_list_id": dormant,
        "never_suggest": never,
        "big_account_followers": big,
        "daily_cap": cap,
        "round_size": size,
        "needs_look_keywords": keywords,
        "needs_look_patterns": compiled,
        "needs_look_pairs": clean_pairs,
    }


def account_flags(account, dormant_ids, config):
    flags = []
    if needs_look(account.get("description"), config):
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
    flags = account_flags(account, dormant_ids, config)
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


def follow_rank(item):
    if item["follows_back"] == "no":
        return 0
    return 1


def follower_rank(item):
    text = item["followers"]
    if text == "":
        return (1, 0)
    return (0, int(text))


def sort_key(item, easiest_first=False):
    missing = 1 if item["days"] is None else 0
    days_key = 0 if item["days"] is None else -item["days"]
    if not easiest_first:
        return (GROUP_ORDER.index(item["group"]), missing, days_key, item["tie"])
    return (
        EASY_GROUP_ORDER.index(item["group"]),
        SILENCE_BUCKETS.get(item["bucket"], 0),
        follow_rank(item),
        missing,
        days_key,
        follower_rank(item),
        item["tie"],
    )


def normalize_handle(value):
    text = value.strip()
    if text.startswith("@"):
        text = text[1:]
    return text.casefold()


def decision_entry(item, where):
    handles = []
    user_ids = []
    if isinstance(item, str):
        raw = item.strip()
        if raw == "":
            raise ValueError(f"{where} needs handle, username, or user_id")
        handles.append(normalize_handle(raw))
        return handles, user_ids
    if not isinstance(item, dict):
        raise ValueError(f"{where} must be a handle or object")
    raw_handle = item.get("handle")
    if raw_handle is None:
        raw_handle = item.get("username")
    raw_id = item.get("user_id")
    if raw_id is None:
        raw_id = item.get("x_user_id")
    if raw_handle is None and raw_id is None:
        raise ValueError(f"{where} needs handle, username, or user_id")
    if raw_handle is not None:
        if not isinstance(raw_handle, str) or raw_handle.strip() == "":
            raise ValueError(f"{where} needs handle, username, or user_id")
        handle = normalize_handle(raw_handle)
        if handle == "":
            raise ValueError(f"{where} needs handle, username, or user_id")
        handles.append(handle)
    if raw_id is not None:
        if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            raise ValueError(f"{where} user_id must be a string or integer")
        user_id = str(raw_id).strip()
        if user_id == "":
            raise ValueError(f"{where} user_id must be a string or integer")
        user_ids.append(user_id)
    return handles, user_ids


def load_decisions(path):
    file_path = Path(path)
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"decisions not found: {file_path}") from exc
    except OSError as exc:
        raise ValueError(f"decisions are not readable: {file_path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {file_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("decisions root must be an object")
    handles = set()
    user_ids = set()
    for key in DECISION_LISTS:
        if key not in payload:
            continue
        items = payload[key]
        if not isinstance(items, list):
            raise ValueError(f"decisions {key} must be a list")
        for index, item in enumerate(items):
            found_handles, found_ids = decision_entry(item, f"decisions {key}[{index}]")
            handles |= set(found_handles)
            user_ids |= set(found_ids)
    return {"handles": handles, "user_ids": user_ids}


def build_report(
    rows,
    protected_ids,
    dormant_ids,
    config,
    as_of,
    easiest_first=False,
    excluded_handles=None,
    excluded_user_ids=None,
):
    protected = {str(item) for item in protected_ids}
    dormant = {str(item) for item in dormant_ids}
    excluded = {normalize_handle(item) for item in (excluded_handles or []) if item}
    excluded_ids = {str(item) for item in (excluded_user_ids or []) if str(item) != ""}
    items = []
    for account in rows:
        handle = account.get("handle") or ""
        user_id = str(account.get("x_user_id") or "")
        if handle and normalize_handle(handle) in excluded:
            continue
        if user_id and user_id in excluded_ids:
            continue
        item = classify(account, protected, dormant, config, as_of)
        if item is not None:
            items.append(item)
    items.sort(key=lambda item: sort_key(item, easiest_first))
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
    order = EASY_GROUP_ORDER if easiest_first else GROUP_ORDER
    for name in order:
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
    parser.add_argument(
        "--cap",
        type=int,
        help="Daily pick limit. Overrides daily_cap from config, including 50 or 100.",
    )
    parser.add_argument(
        "--easiest-first",
        action="store_true",
        help=(
            "Put no-follow-back accounts first, then silent mutuals. "
            "Within each bucket, prefer accounts that do not follow back."
        ),
    )
    parser.add_argument(
        "--decisions",
        help=(
            "Read-only JSON decisions log. Handles or user ids in unfollowed, keep, "
            "kept, parked, or dormant_friends are left out of rounds and needs_look."
        ),
    )
    args = parser.parse_args(argv)
    try:
        as_of = parse_day(args.as_of, "--as-of")
        config = load_config(args.config)
        if args.cap is not None:
            if args.cap < 0:
                raise ValueError("--cap must be an integer")
            config["daily_cap"] = args.cap
        excluded = {"handles": set(), "user_ids": set()}
        if args.decisions:
            excluded = load_decisions(args.decisions)
        conn = open_readonly(args.db)
        try:
            rows = read_accounts(conn)
            require_imported_lists(conn, config, args.db)
            protected = member_ids(conn, config["protected_list_ids"])
            dormant = member_ids(conn, [config["dormant_list_id"]])
        finally:
            conn.close()
        report = build_report(
            rows,
            protected,
            dormant,
            config,
            as_of,
            easiest_first=args.easiest_first,
            excluded_handles=excluded["handles"],
            excluded_user_ids=excluded["user_ids"],
        )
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

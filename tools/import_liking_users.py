#!/usr/bin/env python3
"""Import saved X API v2 liking_users pages, one post at a time, into the store."""

import argparse
import json
import re
import sys
from pathlib import Path

from ingest_posts import (
    connect,
    ingest_engagements,
    parse_user,
    read_data,
    read_payload,
    refuse_aggregate_likes,
    snapshot_date_from_arg,
)

PAGE_NAME = re.compile(r"^([0-9]+)(?:\.page([0-9]+))?\.json$")


def page_number(match):
    raw = match.group(2)
    if raw is None:
        return 1
    number = int(raw)
    if number < 2:
        raise ValueError(f"{match.group(0)} needs a page number of 2 or more")
    return number


def list_pages(directory):
    path = Path(directory)
    if not path.is_dir():
        raise ValueError(f"directory not found: {path}")
    grouped = {}
    for file_path in sorted(path.iterdir()):
        if not file_path.is_file() or file_path.suffix.casefold() != ".json":
            continue
        match = PAGE_NAME.fullmatch(file_path.name)
        if match is None:
            raise ValueError(f"{file_path.name} needs a post id in the file name")
        post_id = match.group(1)
        number = page_number(match)
        pages = grouped.setdefault(post_id, {})
        if number in pages:
            raise ValueError(f"duplicate liking_users page {number} for {post_id}")
        pages[number] = file_path
    if not grouped:
        raise ValueError(f"no liking_users pages in {path}")
    ordered = []
    for post_id in sorted(grouped, key=lambda value: (len(value), value)):
        pages = grouped[post_id]
        expected = 1
        files = []
        while expected in pages:
            files.append(pages[expected])
            expected += 1
        if len(files) != len(pages) or 1 not in pages:
            raise ValueError(f"liking_users pages for {post_id} are incomplete; load all pages")
        ordered.append((post_id, files))
    return ordered


def read_page(path):
    payload = read_payload(path)
    refuse_aggregate_likes(payload, path.name)
    data = read_data(payload)
    users = []
    for index, item in enumerate(data):
        parse_user(item, f"{path.name} data[{index}]")
        users.append(item)
    meta = payload.get("meta")
    next_token = None
    if isinstance(meta, dict):
        next_token = meta.get("next_token")
    return users, bool(next_token)


def read_post_pages(post_id, files):
    users = []
    seen = set()
    for index, path in enumerate(files):
        page_users, has_next = read_page(path)
        last = index == len(files) - 1
        if has_next and last:
            raise ValueError(
                f"liking_users page for {post_id} is incomplete; load all pages"
            )
        if not has_next and not last:
            raise ValueError(
                f"liking_users page for {post_id} is incomplete; load all pages"
            )
        for item in page_users:
            user_id = str(item["id"])
            if user_id in seen:
                users = [row for row in users if str(row["id"]) != user_id]
            else:
                seen.add(user_id)
            users.append(item)
    return users


def write_page(directory, post_id, users):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{post_id}.json"
    payload = {"data": users, "meta": {"result_count": len(users)}}
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def require_posts(conn, post_ids):
    for post_id in post_ids:
        found = conn.execute(
            "SELECT 1 FROM posts WHERE x_post_id = ?",
            (post_id,),
        ).fetchone()
        if found is None:
            raise ValueError(f"post not in store: {post_id}")


def import_pages(conn, pages, page_count, snapshot_date, out_dir):
    require_posts(conn, [post_id for post_id, _users in pages])
    likes = 0
    summary = None
    for post_id, users in pages:
        if out_dir is not None:
            write_page(out_dir, post_id, users)
        rows = [
            {
                "user": parse_user(item, f"{post_id} data[{index}]"),
                "source_post_id": None,
            }
            for index, item in enumerate(users)
        ]
        summary = ingest_engagements(conn, "like", post_id, rows, snapshot_date)
        likes += len(rows)
    return {
        "snapshot_date": snapshot_date,
        "posts": len(pages),
        "pages": page_count,
        "likes": likes,
        "engagements": summary["engagements"],
        "accounts": summary["accounts"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Import saved X API v2 liking_users pages for posts already in the store. "
            "Does not call the network."
        )
    )
    parser.add_argument("--db", required=True, help="SQLite database file to create or update")
    parser.add_argument(
        "--dir",
        required=True,
        help="Directory of liking_users pages named by post id",
    )
    parser.add_argument(
        "--out",
        help="Directory for one combined liking_users page per post",
    )
    parser.add_argument(
        "--date",
        help="Date YYYY-MM-DD for account first_seen and last_seen (default: today UTC)",
    )
    args = parser.parse_args(argv)
    try:
        snapshot_date = snapshot_date_from_arg(args.date)
        grouped = list_pages(args.dir)
        loaded = []
        page_count = 0
        for post_id, files in grouped:
            users = read_post_pages(post_id, files)
            loaded.append((post_id, users))
            page_count += len(files)
        out_dir = Path(args.out) if args.out else None
        conn = connect(args.db)
        try:
            summary = import_pages(conn, loaded, page_count, snapshot_date, out_dir)
        finally:
            conn.close()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())

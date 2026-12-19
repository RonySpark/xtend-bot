import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from test_ingest_posts import DATE, POSTS, run_lint, run_posts
from test_score_neighbours import SINCE, UNTIL, run_score

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "import_liking_users.py"
INGEST = ROOT / "tools" / "ingest_posts.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
PAGE1 = FIXTURES / "liking_users_2001_page1.json"
PAGE2 = FIXTURES / "liking_users_2001_page2.json"
PAGE_2003 = FIXTURES / "liking_users_2003.json"
AGGREGATE = FIXTURES / "likes_aggregate.json"


def write_dir(path, files):
    path.mkdir()
    for name, source in files.items():
        target = path / name
        if isinstance(source, Path):
            target.write_bytes(source.read_bytes())
        else:
            target.write_text(json.dumps(source), encoding="utf-8")
    return path


def run_import(db, source, out=None, check=True):
    command = [
        sys.executable,
        str(TOOL),
        "--db",
        str(db),
        "--dir",
        str(source),
        "--date",
        DATE,
    ]
    if out is not None:
        command.extend(["--out", str(out)])
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    if check:
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)
    return completed


def like_rows(db):
    conn = sqlite3.connect(db)
    rows = conn.execute(
        """
        SELECT posts.x_post_id, accounts.x_user_id, accounts.handle
        FROM engagements
        JOIN posts ON posts.id = engagements.post_id
        JOIN accounts ON accounts.id = engagements.account_id
        WHERE engagements.kind = 'like'
        ORDER BY posts.x_post_id, accounts.x_user_id
        """
    ).fetchall()
    conn.close()
    return rows


def ranked_likes(payload, key):
    return [
        (row["x_user_id"], row["handle"], row["score"], row["likes"], row["replies"])
        for row in payload[key]
    ]


def test_per_post_liking_users_pages_score_likes(tmp_path):
    originals = {
        path: path.read_bytes()
        for path in (POSTS, PAGE1, PAGE2, PAGE_2003)
    }
    saved = write_dir(
        tmp_path / "saved",
        {
            "2001.json": PAGE1,
            "2001.page2.json": PAGE2,
            "2003.json": PAGE_2003,
        },
    )
    ready = tmp_path / "ready"
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")

    summary = run_import(db, saved, out=ready)
    assert summary == {
        "snapshot_date": DATE,
        "posts": 2,
        "pages": 3,
        "likes": 3,
        "engagements": 3,
        "accounts": 4,
    }
    assert like_rows(db) == [
        ("2001", "1001", "sample_user_1"),
        ("2001", "1002", "sample_user_2"),
        ("2003", "1005", "sample_user_5"),
    ]

    written = sorted(path.name for path in ready.glob("*.json"))
    assert written == ["2001.json", "2003.json"]
    page_2001 = json.loads((ready / "2001.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in page_2001["data"]] == ["1001", "1002"]
    assert "next_token" not in page_2001.get("meta", {})
    page_2003 = json.loads((ready / "2003.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in page_2003["data"]] == ["1005"]

    scored = run_score(db)
    assert scored.returncode == 0, scored.stderr
    payload = json.loads(scored.stdout)
    ranked_originals = [
        ("1001", "sample_user_1", 0.708, 1, 0),
        ("1002", "sample_user_2", 0.708, 1, 0),
    ]
    ranked_non_reposts = ranked_originals + [("1005", "sample_user_5", 0.708, 1, 0)]
    assert ranked_likes(payload, "standalone_originals") == ranked_originals
    assert ranked_likes(payload, "non_reposts") == ranked_non_reposts

    again = run_import(db, saved, out=ready)
    assert again["likes"] == 3
    assert again["engagements"] == 3
    assert like_rows(db) == [
        ("2001", "1001", "sample_user_1"),
        ("2001", "1002", "sample_user_2"),
        ("2003", "1005", "sample_user_5"),
    ]

    lint = run_lint(db)
    assert lint.returncode == 0, lint.stdout
    assert lint.stdout == ""
    for path, original in originals.items():
        assert path.read_bytes() == original


def test_written_liking_users_page_loads_through_ingest_posts(tmp_path):
    saved = write_dir(
        tmp_path / "saved",
        {
            "2001.json": PAGE1,
            "2001.page2.json": PAGE2,
        },
    )
    ready = tmp_path / "ready"
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    run_import(db, saved, out=ready)

    other = tmp_path / "other.db"
    run_posts(other, POSTS, "posts", owner="1000")
    loaded = run_posts(other, ready / "2001.json", "like", post="2001")
    assert loaded["kind"] == "like"
    assert loaded["x_post_id"] == "2001"
    assert loaded["upserted"] == 2
    assert like_rows(other) == [
        ("2001", "1001", "sample_user_1"),
        ("2001", "1002", "sample_user_2"),
    ]


def test_missing_next_page_leaves_store_unchanged(tmp_path):
    saved = write_dir(tmp_path / "saved", {"2001.json": PAGE1})
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    before = db.read_bytes()

    completed = run_import(db, saved, check=False)
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "liking_users page for 2001 is incomplete; load all pages"
    assert db.read_bytes() == before
    assert like_rows(db) == []


def test_aggregate_like_totals_are_refused(tmp_path):
    saved = write_dir(tmp_path / "saved", {"2001.json": AGGREGATE})
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    before = db.read_bytes()

    completed = run_import(db, saved, check=False)
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "2001.json data[0] is aggregate like totals"
    assert db.read_bytes() == before
    assert like_rows(db) == []

    scored = run_score(db)
    assert scored.returncode == 0, scored.stderr
    payload = json.loads(scored.stdout)
    assert payload["standalone_originals"] == []
    assert payload["non_reposts"] == []

    ingest = subprocess.run(
        [
            sys.executable,
            str(INGEST),
            "--db",
            str(db),
            "--file",
            str(AGGREGATE),
            "--kind",
            "like",
            "--post",
            "2001",
            "--date",
            DATE,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ingest.returncode == 1
    assert ingest.stdout == ""
    assert ingest.stderr.strip() == "JSON data[0] is aggregate like totals"
    assert like_rows(db) == []


def test_malformed_liking_users_page_is_refused(tmp_path):
    saved = write_dir(
        tmp_path / "saved",
        {
            "2001.json": {
                "data": [{"id": "1001", "name": "Sample User One"}],
                "meta": {"result_count": 1},
            }
        },
    )
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    before = db.read_bytes()

    completed = run_import(db, saved, check=False)
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "2001.json data[0] needs id and username"
    assert db.read_bytes() == before
    assert like_rows(db) == []


def test_unknown_post_file_is_refused(tmp_path):
    saved = write_dir(tmp_path / "saved", {"2999.json": PAGE_2003})
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    before = db.read_bytes()

    completed = run_import(db, saved, check=False)
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "post not in store: 2999"
    assert db.read_bytes() == before
    assert like_rows(db) == []


def test_filename_without_post_id_is_refused(tmp_path):
    saved = write_dir(tmp_path / "saved", {"likes.json": PAGE_2003})
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    before = db.read_bytes()

    completed = run_import(db, saved, check=False)
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "likes.json needs a post id in the file name"
    assert db.read_bytes() == before
    assert like_rows(db) == []

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

from test_ingest_followers import DAY1, run_ingest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "ingest_posts.py"
LINT = ROOT / "tools" / "db_lint.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
POSTS = FIXTURES / "posts_page.json"
LIKES = FIXTURES / "likes_page.json"
REPOSTS = FIXTURES / "reposts_page.json"
QUOTES = FIXTURES / "quotes_page.json"
REPLIES = FIXTURES / "replies_page.json"
REPLIES_TWO = FIXTURES / "replies_two.json"
REPLIES_THREAD = FIXTURES / "replies_thread.json"
REPLIES_OTHER_CONVERSATION = FIXTURES / "replies_other_conversation.json"
REPLIES_NESTED_NO_CONVERSATION = FIXTURES / "replies_nested_no_conversation.json"
REPLIES_SELF_THREAD = FIXTURES / "replies_self_thread.json"
QUOTES_TWO = FIXTURES / "quotes_two.json"
SCORE = ROOT / "tools" / "score_neighbours.py"
LIKES_NO_VERIFIED = FIXTURES / "likes_no_verified.json"
LIKES_VERIFIED_FALSE = FIXTURES / "likes_verified_false.json"
DATE = "2026-01-03"
ENGAGEMENT_FILES = (
    ("like", LIKES),
    ("repost", REPOSTS),
    ("quote", QUOTES),
    ("reply", REPLIES),
)


def run_posts(db, fixture, kind, owner=None, post=None, check=True):
    command = [
        sys.executable,
        str(TOOL),
        "--db",
        str(db),
        "--file",
        str(fixture),
        "--kind",
        kind,
        "--date",
        DATE,
    ]
    if owner is not None:
        command.extend(["--owner", owner])
    if post is not None:
        command.extend(["--post", post])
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


def run_lint(db):
    return subprocess.run(
        [sys.executable, str(LINT), "--db", str(db)],
        capture_output=True,
        text=True,
        check=False,
    )


def load_posts_and_engagements(db):
    posts = run_posts(db, POSTS, "posts", owner="1000")
    engagements = [
        run_posts(db, fixture, kind, post="2001")
        for kind, fixture in ENGAGEMENT_FILES
    ]
    return posts, engagements


def test_reingest_posts_and_engagements_is_idempotent(tmp_path):
    originals = {
        path: path.read_bytes()
        for path in (POSTS, LIKES, REPOSTS, QUOTES, REPLIES)
    }
    db = tmp_path / "xtend.db"
    posts, engagements = load_posts_and_engagements(db)
    assert posts == {
        "snapshot_date": DATE,
        "kind": "posts",
        "upserted": 3,
        "reposts": 1,
        "posts": 3,
        "accounts": 1,
    }
    assert [item["kind"] for item in engagements] == [
        "like",
        "repost",
        "quote",
        "reply",
    ]
    assert [item["upserted"] for item in engagements] == [1, 1, 1, 1]
    assert engagements[-1]["engagements"] == 4
    assert engagements[-1]["accounts"] == 5
    assert engagements[-1]["x_post_id"] == "2001"

    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM engagements").fetchone()[0] == 4
    rows = conn.execute(
        """
        SELECT accounts.handle, engagements.kind
        FROM engagements
        JOIN posts ON posts.id = engagements.post_id
        JOIN accounts ON accounts.id = engagements.account_id
        WHERE posts.x_post_id = '2001'
        ORDER BY engagements.kind, accounts.handle
        """
    ).fetchall()
    assert rows == [
        ("sample_user_1", "like"),
        ("sample_user_3", "quote"),
        ("sample_user_4", "reply"),
        ("sample_user_2", "repost"),
    ]
    assert conn.execute(
        "SELECT COUNT(*) FROM posts WHERE x_post_id IN ('3001', '3002', '9001')"
    ).fetchone()[0] == 0

    again_posts, again_engagements = load_posts_and_engagements(db)
    assert again_posts["posts"] == 3
    assert again_posts["accounts"] == 5
    assert again_posts["reposts"] == 1
    assert [item["engagements"] for item in again_engagements] == [4, 4, 4, 4]
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM engagements").fetchone()[0] == 4
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 5
    conn.close()

    completed = run_lint(db)
    assert completed.returncode == 0, completed.stdout
    assert completed.stdout == ""
    for path, original in originals.items():
        assert path.read_bytes() == original


def test_engagement_for_missing_post_is_refused(tmp_path):
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    before = sqlite3.connect(db)
    posts_before = before.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    accounts_before = before.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    before.close()

    completed = run_posts(db, LIKES, "like", post="2999", check=False)
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == "post not in store: 2999"

    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    assert conn.execute("SELECT COUNT(*) FROM engagements").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == posts_before
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == accounts_before
    assert conn.execute(
        "SELECT 1 FROM accounts WHERE x_user_id = '1001'"
    ).fetchone() is None
    assert list(conn.execute("PRAGMA foreign_key_check")) == []
    conn.close()

    lint = run_lint(db)
    assert lint.returncode == 0, lint.stdout
    assert lint.stdout == ""


def test_plain_repost_is_flagged_on_the_owner(tmp_path):
    db = tmp_path / "xtend.db"
    summary = run_posts(db, POSTS, "posts", owner="1000")
    assert summary["reposts"] == 1
    assert summary["posts"] == 3

    conn = sqlite3.connect(db)
    rows = conn.execute(
        """
        SELECT posts.x_post_id, posts.text, posts.created_at, posts.is_repost,
               accounts.handle, accounts.x_user_id
        FROM posts
        JOIN accounts ON accounts.id = posts.account_id
        ORDER BY posts.x_post_id
        """
    ).fetchall()
    assert rows == [
        (
            "2001",
            "Synthetic post one.",
            "2026-01-03T15:04:05.000Z",
            0,
            "sample_owner",
            "1000",
        ),
        (
            "2002",
            "Synthetic post by someone else.",
            "2026-01-04T15:04:05.000Z",
            1,
            "sample_owner",
            "1000",
        ),
        (
            "2003",
            "Synthetic quote of another post.",
            "2026-01-05T15:04:05.000Z",
            0,
            "sample_owner",
            "1000",
        ),
    ]
    assert conn.execute(
        "SELECT 1 FROM posts WHERE x_post_id = '9001'"
    ).fetchone() is None
    assert conn.execute(
        "SELECT 1 FROM accounts WHERE x_user_id = '1009'"
    ).fetchone() is None
    assert conn.execute(
        "SELECT follows_me, i_follow FROM accounts WHERE x_user_id = '1000'"
    ).fetchone() == (0, 0)
    assert conn.execute(
        """
        SELECT x_post_id, reference_type
        FROM posts
        ORDER BY x_post_id
        """
    ).fetchall() == [
        ("2001", "none"),
        ("2002", "none"),
        ("2003", "quote"),
    ]
    conn.close()


def verified_of(conn, x_user_id):
    return conn.execute(
        "SELECT verified FROM accounts WHERE x_user_id = ?",
        (x_user_id,),
    ).fetchone()[0]


def test_missing_verified_keeps_existing_flag(tmp_path):
    db = tmp_path / "xtend.db"
    run_ingest(db, DAY1, "followers", "2026-01-01")
    run_posts(db, POSTS, "posts", owner="1000")
    run_posts(db, LIKES_NO_VERIFIED, "like", post="2001")

    conn = sqlite3.connect(db)
    assert verified_of(conn, "1002") == 1
    assert verified_of(conn, "1006") == 0
    conn.close()

    run_posts(db, LIKES_VERIFIED_FALSE, "like", post="2001")
    conn = sqlite3.connect(db)
    assert verified_of(conn, "1002") == 0
    conn.close()


def source_ids(conn, x_user_id, kind):
    rows = conn.execute(
        """
        SELECT engagements.source_post_id
        FROM engagements
        JOIN posts ON posts.id = engagements.post_id
        JOIN accounts ON accounts.id = engagements.account_id
        WHERE posts.x_post_id = '2001'
          AND accounts.x_user_id = ?
          AND engagements.kind = ?
        ORDER BY engagements.source_post_id
        """,
        (x_user_id, kind),
    ).fetchall()
    return [row[0] for row in rows]


def test_two_replies_from_one_person_stay_two_rows(tmp_path):
    original = REPLIES_TWO.read_bytes()
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    first = run_posts(db, REPLIES_TWO, "reply", post="2001")
    assert first["upserted"] == 2

    conn = sqlite3.connect(db)
    assert source_ids(conn, "1004", "reply") == ["3002", "3004"]
    conn.close()

    second = run_posts(db, REPLIES_TWO, "reply", post="2001")
    conn = sqlite3.connect(db)
    assert source_ids(conn, "1004", "reply") == ["3002", "3004"]
    assert second["engagements"] == 2
    conn.close()
    assert REPLIES_TWO.read_bytes() == original

    run_posts(db, QUOTES_TWO, "quote", post="2001")
    run_posts(db, QUOTES_TWO, "quote", post="2001")
    conn = sqlite3.connect(db)
    assert source_ids(conn, "1003", "quote") == ["3011", "3012"]
    conn.close()

    run_posts(db, LIKES, "like", post="2001")
    run_posts(db, LIKES, "like", post="2001")
    conn = sqlite3.connect(db)
    assert source_ids(conn, "1001", "like") == [None]
    conn.close()

    lint = run_lint(db)
    assert lint.returncode == 0, lint.stdout
    assert lint.stdout == ""


def reply_rows(conn, x_post_id="2001"):
    return conn.execute(
        """
        SELECT accounts.x_user_id, engagements.source_post_id
        FROM engagements
        JOIN posts ON posts.id = engagements.post_id
        JOIN accounts ON accounts.id = engagements.account_id
        WHERE posts.x_post_id = ?
          AND engagements.kind = 'reply'
        ORDER BY engagements.source_post_id
        """,
        (x_post_id,),
    ).fetchall()


def run_score(db):
    return subprocess.run(
        [
            sys.executable,
            str(SCORE),
            "--db",
            str(db),
            "--since",
            "2026-01-01T00:00:00Z",
            "--until",
            "2026-01-08T00:00:00Z",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_thread_replies_attach_to_the_root_post(tmp_path):
    originals = {
        path: path.read_bytes()
        for path in (
            REPLIES_THREAD,
            REPLIES_OTHER_CONVERSATION,
            REPLIES_NESTED_NO_CONVERSATION,
            REPLIES_SELF_THREAD,
        )
    }
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    first = run_posts(db, REPLIES_THREAD, "reply", post="2001")
    assert first["upserted"] == 5
    assert first["engagements"] == 5

    conn = sqlite3.connect(db)
    assert reply_rows(conn) == [
        ("1004", "3301"),
        ("1005", "3302"),
        ("1004", "3303"),
        ("1004", "3304"),
        ("1004", "3305"),
    ]
    conn.close()

    scored = run_score(db)
    assert scored.returncode == 0, scored.stderr
    payload = json.loads(scored.stdout)
    by_id = {
        row["x_user_id"]: row
        for row in payload["standalone_originals"]
    }
    assert by_id["1004"]["replies"] == 3
    assert by_id["1005"]["replies"] == 1
    assert payload["reply_cap"] == 3

    again = run_posts(db, REPLIES_THREAD, "reply", post="2001")
    assert again["engagements"] == 5
    conn = sqlite3.connect(db)
    assert reply_rows(conn) == [
        ("1004", "3301"),
        ("1005", "3302"),
        ("1004", "3303"),
        ("1004", "3304"),
        ("1004", "3305"),
    ]
    conn.close()

    self_reply = run_posts(db, REPLIES_SELF_THREAD, "reply", post="2001")
    assert self_reply["upserted"] == 1
    conn = sqlite3.connect(db)
    assert ("1000", "3307") in reply_rows(conn)
    conn.close()
    scored = run_score(db)
    assert scored.returncode == 0, scored.stderr
    payload = json.loads(scored.stdout)
    handles = {row["x_user_id"] for row in payload["standalone_originals"]}
    assert "1000" not in handles

    other = run_posts(
        db, REPLIES_OTHER_CONVERSATION, "reply", post="2001", check=False
    )
    assert other.returncode == 1
    assert other.stdout == ""
    assert other.stderr.strip() == "data[0] does not reference post 2001"
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT 1 FROM accounts WHERE x_user_id = '1006'"
    ).fetchone() is None
    assert ("1006", "4401") not in reply_rows(conn)
    conn.close()

    missing = run_posts(
        db, REPLIES_NESTED_NO_CONVERSATION, "reply", post="2001", check=False
    )
    assert missing.returncode == 1
    assert missing.stdout == ""
    assert missing.stderr.strip() == "data[0] does not reference post 2001"
    conn = sqlite3.connect(db)
    assert ("1005", "3306") not in reply_rows(conn)
    assert reply_rows(conn) == [
        ("1004", "3301"),
        ("1005", "3302"),
        ("1004", "3303"),
        ("1004", "3304"),
        ("1004", "3305"),
        ("1000", "3307"),
    ]
    conn.close()

    lint = run_lint(db)
    assert lint.returncode == 0, lint.stdout
    assert lint.stdout == ""
    for path, original in originals.items():
        assert path.read_bytes() == original


def test_direct_reply_without_conversation_id_still_loads(tmp_path):
    db = tmp_path / "xtend.db"
    run_posts(db, POSTS, "posts", owner="1000")
    summary = run_posts(db, REPLIES, "reply", post="2001")
    assert summary["upserted"] == 1
    conn = sqlite3.connect(db)
    assert reply_rows(conn) == [("1004", "3002")]
    conn.close()


def write_posts(path, posts):
    path.write_text(
        json.dumps(
            {
                "data": posts,
                "includes": {
                    "users": [
                        {
                            "id": "1000",
                            "username": "sample_owner",
                            "verified": False,
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )


def owner_post(post_id, text, refs=None):
    item = {
        "id": post_id,
        "text": text,
        "author_id": "1000",
        "created_at": "2026-01-03T15:04:05.000Z",
    }
    if refs is not None:
        item["referenced_tweets"] = refs
    return item


def test_skill_stores_reference_type():
    skill = (ROOT / "skills" / "ingest-posts" / "SKILL.md").read_text(encoding="utf-8")
    for phrase in (
        "reference_type",
        "A post with both `replied_to` and `quoted` is stored as reply",
        "A post that is absent from that page stays null",
        "conversation_id",
        "A nested reply in that conversation is stored on the root post",
    ):
        assert phrase in skill, phrase


def test_reference_type_comes_from_referenced_tweets(tmp_path):
    page = tmp_path / "posts.json"
    write_posts(
        page,
        [
            owner_post("6101", "Synthetic post."),
            owner_post(
                "6102",
                "Synthetic reply.",
                [{"type": "replied_to", "id": "7001"}],
            ),
            owner_post(
                "6103",
                "Synthetic quote.",
                [{"type": "quoted", "id": "7002"}],
            ),
            owner_post(
                "6104",
                "Synthetic reply that also quotes.",
                [
                    {"type": "replied_to", "id": "7003"},
                    {"type": "quoted", "id": "7004"},
                ],
            ),
            owner_post("6105", "Synthetic post with an empty reference list.", []),
            owner_post(
                "6106",
                "Synthetic repost.",
                [{"type": "retweeted", "id": "7005"}],
            ),
            owner_post(
                "6107",
                "Synthetic post with another reference.",
                [{"type": "other", "id": "7006"}],
            ),
        ],
    )
    db = tmp_path / "xtend.db"
    run_posts(db, page, "posts", owner="1000")
    conn = sqlite3.connect(db)
    rows = conn.execute(
        """
        SELECT x_post_id, is_repost, reference_type
        FROM posts
        ORDER BY x_post_id
        """
    ).fetchall()
    conn.close()
    assert rows == [
        ("6101", 0, "none"),
        ("6102", 0, "reply"),
        ("6103", 0, "quote"),
        ("6104", 0, "reply"),
        ("6105", 0, "none"),
        ("6106", 1, "none"),
        ("6107", 0, "none"),
    ]


def test_existing_rows_stay_unknown_until_reingest(tmp_path):
    db = tmp_path / "xtend.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY,
            handle TEXT NOT NULL,
            x_user_id TEXT NOT NULL UNIQUE,
            follows_me INTEGER NOT NULL DEFAULT 0 CHECK (follows_me IN (0, 1)),
            i_follow INTEGER NOT NULL DEFAULT 0 CHECK (i_follow IN (0, 1)),
            verified INTEGER DEFAULT 0 CHECK (verified IN (0, 1)),
            followers_count INTEGER,
            following_count INTEGER,
            last_post_at TEXT,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            x_post_id TEXT NOT NULL UNIQUE,
            account_id INTEGER NOT NULL REFERENCES accounts (id),
            text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            is_repost INTEGER NOT NULL DEFAULT 0 CHECK (is_repost IN (0, 1))
        );
        """
    )
    conn.execute(
        """
        INSERT INTO accounts (
            handle, x_user_id, follows_me, i_follow, verified,
            first_seen, last_seen
        ) VALUES ('sample_owner', '1000', 0, 0, 0, '2026-01-01', '2026-01-01')
        """
    )
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost)
        VALUES ('2099', 1, 'Synthetic older post.', '2026-01-02T00:00:00.000Z', 0)
        """
    )
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost)
        VALUES ('2100', 1, 'Synthetic older post two.', '2026-01-02T01:00:00.000Z', 0)
        """
    )
    conn.commit()
    conn.close()

    first = tmp_path / "first.json"
    write_posts(
        first,
        [
            owner_post(
                "2001",
                "Synthetic quote.",
                [{"type": "quoted", "id": "7002"}],
            ),
            owner_post(
                "2004",
                "Synthetic reply.",
                [{"type": "replied_to", "id": "7001"}],
            ),
        ],
    )
    run_posts(db, first, "posts", owner="1000")
    conn = sqlite3.connect(db)
    names = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    assert "reference_type" in names
    stored = dict(
        conn.execute(
            "SELECT x_post_id, reference_type FROM posts ORDER BY x_post_id"
        ).fetchall()
    )
    conn.close()
    assert stored == {
        "2001": "quote",
        "2004": "reply",
        "2099": None,
        "2100": None,
    }

    second = tmp_path / "second.json"
    write_posts(
        second,
        [
            owner_post(
                "2100",
                "Synthetic older post two.",
                [{"type": "quoted", "id": "7008"}],
            )
        ],
    )
    run_posts(db, second, "posts", owner="1000")
    run_posts(db, second, "posts", owner="1000")
    conn = sqlite3.connect(db)
    stored = dict(
        conn.execute(
            "SELECT x_post_id, reference_type FROM posts ORDER BY x_post_id"
        ).fetchall()
    )
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 4
    conn.close()
    assert stored["2099"] is None
    assert stored["2100"] == "quote"
    assert stored["2001"] == "quote"
    assert stored["2004"] == "reply"

    lint = run_lint(db)
    assert lint.returncode == 0, lint.stdout
    assert lint.stdout == ""

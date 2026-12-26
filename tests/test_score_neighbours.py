import json
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "score_neighbours.py"
SCHEMA = ROOT / "schema.sql"
SINCE = "2026-01-01T00:00:00Z"
UNTIL = "2026-01-06T00:00:00Z"

# Local sum. Coefficients are home-mixer probability weights
# (like 0.708, repost 1.0, quote 7.0, reply 5.0), not points per engagement.
# The window is [since, until). A plain repost adds nothing, and the post's
# author does not score on their own post. Displayed scores are rounded to
# 3 decimals. Rank uses the exact sum.
#
# sample_user_1: 1*0.708 + min(4, 3)*5.0 + 1*7.0 = 0.708 + 15 + 7 = 22.708.
#   A like on plain repost 2002 adds 0. A like on 2009, after the window, adds 0.
# sample_user_4: 2*5.0 + 2*5.0 = 20.0.
# sample_user_3: 2*7.0 = 14.0. A like on plain repost 2002 adds 0.
# sample_user_6: 1*7.0 = 7.0.
# sample_user_2: 1*1.0 + 1*5.0 = 6.0.
#   A like on 2010, whose created_at equals until, adds 0.
# sample_user_5: 1*5.0 = 5.0.
RANKED = [
        {
            "rank": 1,
            "x_user_id": "1001",
            "handle": "sample_user_1",
            "score": 22.708,
            "likes": 1,
            "reposts": 0,
            "quotes": 1,
            "replies": 3,
        },
        {
            "rank": 2,
            "x_user_id": "1004",
            "handle": "sample_user_4",
            "score": 20.0,
            "likes": 0,
            "reposts": 0,
            "quotes": 0,
            "replies": 4,
        },
        {
            "rank": 3,
            "x_user_id": "1003",
            "handle": "sample_user_3",
            "score": 14.0,
            "likes": 0,
            "reposts": 0,
            "quotes": 2,
            "replies": 0,
        },
        {
            "rank": 4,
            "x_user_id": "1006",
            "handle": "sample_user_6",
            "score": 7.0,
            "likes": 0,
            "reposts": 0,
            "quotes": 1,
            "replies": 0,
        },
        {
            "rank": 5,
            "x_user_id": "1002",
            "handle": "sample_user_2",
            "score": 6.0,
            "likes": 0,
            "reposts": 1,
            "quotes": 0,
            "replies": 1,
        },
        {
            "rank": 6,
            "x_user_id": "1005",
            "handle": "sample_user_5",
            "score": 5.0,
            "likes": 0,
            "reposts": 0,
            "quotes": 0,
            "replies": 1,
        },
    ]

EXPECTED = {
    "since": SINCE,
    "until": UNTIL,
    "weights": {"like": 0.708, "repost": 1.0, "quote": 7.0, "reply": 5.0},
    "reply_cap": 3,
    "unknown_posts": 0,
    "standalone_originals": RANKED,
    "non_reposts": RANKED,
}


def add_account(conn, handle, x_user_id):
    conn.execute(
        """
        INSERT INTO accounts (
            handle, x_user_id, follows_me, i_follow, verified,
            first_seen, last_seen
        ) VALUES (?, ?, 0, 0, 0, '2026-01-01', '2026-01-01')
        """,
        (handle, x_user_id),
    )


def add_post(conn, x_post_id, created_at, is_repost, reference_type="none"):
    names = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    if "reference_type" not in names:
        conn.execute("ALTER TABLE posts ADD COLUMN reference_type TEXT")
    conn.execute(
        """
        INSERT INTO posts (
            x_post_id, account_id, text, created_at, is_repost, reference_type
        ) VALUES (?, 1, 'Synthetic post.', ?, ?, ?)
        """,
        (x_post_id, created_at, is_repost, reference_type),
    )


def post_row(conn, x_post_id):
    return conn.execute(
        "SELECT id FROM posts WHERE x_post_id = ?",
        (x_post_id,),
    ).fetchone()[0]


def account_row(conn, x_user_id):
    return conn.execute(
        "SELECT id FROM accounts WHERE x_user_id = ?",
        (x_user_id,),
    ).fetchone()[0]


def add_engagement(conn, x_post_id, x_user_id, kind, source_post_id=None):
    conn.execute(
        """
        INSERT INTO engagements (post_id, account_id, kind, source_post_id)
        VALUES (?, ?, ?, ?)
        """,
        (post_row(conn, x_post_id), account_row(conn, x_user_id), kind, source_post_id),
    )


def build_store(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_account(conn, "sample_owner", "1000")
    for handle, user_id in (
        ("sample_user_1", "1001"),
        ("sample_user_2", "1002"),
        ("sample_user_3", "1003"),
        ("sample_user_4", "1004"),
        ("sample_user_5", "1005"),
        ("sample_user_6", "1006"),
    ):
        add_account(conn, handle, user_id)
    add_post(conn, "2001", "2026-01-03T15:04:05.000Z", 0)
    add_post(conn, "2002", "2026-01-04T15:04:05.000Z", 1)
    add_post(conn, "2003", "2026-01-05T12:00:00.000Z", 0)
    add_post(conn, "2009", "2026-01-10T00:00:00.000Z", 0)
    add_post(conn, "2010", "2026-01-06T00:00:00.000Z", 0)
    add_engagement(conn, "2001", "1001", "like")
    for source_id in ("3101", "3102", "3103", "3104"):
        add_engagement(conn, "2001", "1001", "reply", source_id)
    add_engagement(conn, "2001", "1001", "quote", "3201")
    add_engagement(conn, "2002", "1001", "like")
    add_engagement(conn, "2009", "1001", "like")
    add_engagement(conn, "2001", "1000", "like")
    add_engagement(conn, "2001", "1002", "repost")
    add_engagement(conn, "2003", "1002", "reply", "3110")
    add_engagement(conn, "2010", "1002", "like")
    add_engagement(conn, "2001", "1003", "quote", "3211")
    add_engagement(conn, "2001", "1003", "quote", "3212")
    add_engagement(conn, "2002", "1003", "like")
    add_engagement(conn, "2001", "1004", "reply", "3121")
    add_engagement(conn, "2001", "1004", "reply", "3122")
    add_engagement(conn, "2003", "1004", "reply", "3123")
    add_engagement(conn, "2003", "1004", "reply", "3124")
    add_engagement(conn, "2001", "1005", "reply", "3131")
    add_engagement(conn, "2003", "1006", "quote", "3221")
    conn.commit()
    conn.close()


def test_skill_calls_weights_probability_coefficients():
    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    assert "probability coefficients" in skill
    assert "local heuristic" in skill


def test_default_weights_match_pinned_algorithm():
    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    source = TOOL.read_text(encoding="utf-8")
    for text in (skill, readme):
        assert "quote 7.0" in text
        assert "reply 5.0" in text
        assert "303c941a" in text
        assert "line 558" in text
        assert "line 47" in text
        assert "line 216" in text
        assert "706805eb" not in text
        assert "line 551" not in text
        assert "line 203" not in text
    assert '"quote": 7.0' in source
    assert '"reply": 5.0' in source
    assert '"like": 0.708' in source
    assert '"repost": 1.0' in source
    assert "303c941a" in source
    assert "706805eb" not in source
    assert "52d45989" not in source


def test_quote_scores_seven_and_reply_scores_five(tmp_path):
    db = tmp_path / "xtend.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_account(conn, "sample_owner", "1000")
    add_account(conn, "sample_user_a", "1101")
    add_account(conn, "sample_user_b", "1102")
    add_post(conn, "2201", "2026-01-03T15:04:05.000Z", 0)
    add_engagement(conn, "2201", "1101", "reply", "4101")
    add_engagement(conn, "2201", "1102", "quote", "4201")
    conn.commit()
    conn.close()

    completed = run_score(db)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["weights"] == {
        "like": 0.708,
        "repost": 1.0,
        "quote": 7.0,
        "reply": 5.0,
    }
    for key in ("standalone_originals", "non_reposts"):
        ranked = payload[key]
        assert [(row["x_user_id"], row["score"], row["quotes"], row["replies"]) for row in ranked] == [
            ("1102", 7.0, 1, 0),
            ("1101", 5.0, 0, 1),
        ]


def test_ranking_matches_hand_score(tmp_path):
    db = tmp_path / "xtend.db"
    build_store(db)
    before = db.read_bytes()
    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--since",
            SINCE,
            "--until",
            UNTIL,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == EXPECTED
    assert db.read_bytes() == before


def test_mutual_follow_does_not_change_reply_score(tmp_path):
    db = tmp_path / "xtend.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_account(conn, "sample_owner", "1000")
    add_account(conn, "sample_user_7", "1007")
    add_account(conn, "sample_user_8", "1008")
    conn.execute(
        """
        UPDATE accounts
        SET follows_me = 1, i_follow = 1
        WHERE x_user_id = '1007'
        """
    )
    flags = conn.execute(
        """
        SELECT x_user_id, follows_me, i_follow
        FROM accounts
        WHERE x_user_id IN ('1007', '1008')
        ORDER BY x_user_id
        """
    ).fetchall()
    add_post(conn, "2101", "2026-01-03T15:04:05.000Z", 0)
    add_engagement(conn, "2101", "1007", "reply", "4101")
    add_engagement(conn, "2101", "1008", "reply", "4102")
    conn.commit()
    conn.close()
    assert flags == [("1007", 1, 1), ("1008", 0, 0)]

    completed = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--since",
            SINCE,
            "--until",
            UNTIL,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["unknown_posts"] == 0
    for key in ("standalone_originals", "non_reposts"):
        ranked = {row["x_user_id"]: row for row in payload[key]}
        assert ranked["1007"]["replies"] == ranked["1008"]["replies"] == 1
        assert ranked["1007"]["score"] == ranked["1008"]["score"] == 5.0

    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    stated = (
        "X's +15 mutual-follow reply boost applies to non-reply, non-repost posts "
        "(quotes included), never to reply counts"
    )
    assert stated in skill, stated
    assert "only to original posts" not in skill
    for pin in (
        "303c941a",
        "home-mixer/params/param.rs",
        "xai-value-model/weights.rs",
        "510-515",
        "142-149",
    ):
        assert pin in skill, pin
    for stale in ("52d45989", "472-478", "127-134"):
        assert stale not in skill, stale


def test_skill_states_out_of_network_reply_drop():
    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    stated = "For You drops replies and reposts from authors the viewer does not follow"
    ancestors = (
        "The OON filter also drops replies with no loaded ancestors, "
        "even when the author is in-network"
    )
    followed = (
        "A reply or repost from an account the viewer follows is also multiplied by 0.75, "
        "while an in-network original or quote is not"
    )
    for text in (skill, readme):
        assert stated in text, stated
        assert ancestors in text, ancestors
        assert "74-84" not in text, "74-84"
        assert followed in text, followed
        for pin in (
            "EnablePhoenixOonReplies",
            "OonWeightFactor",
            "0.75",
            "Quotes are not removed by that filter",
            "oon_retweet_reply_filter.rs",
            "15-28",
            "74-83",
            "vm-ranker/params.rs",
            "301-306",
            "xai-value-model/scoring.rs",
            "416-424",
            "277-282",
            "EnableOonRescoreForInNetworkRepliesRetweets",
            "303c941ad2758d42e51c1224782d25782e9dcdb6",
        ):
            assert pin in text, pin
        for stale in (
            "e19d150d",
            "260-263",
            "336-344",
            "236-239",
        ):
            assert stale not in text, stale


def test_docs_name_omitted_default_on_ranker_heads():
    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    stated = (
        "The neighbour sum stays on the four per-user signals X's API exposes "
        "(`like`, `repost`, `quote`, `reply`)"
    )
    omitted = (
        "share 2.118, share via DM 5.0, share via copy link 20.0, "
        "follow author 4.0"
    )
    differ = (
        "Copy-link share outweighs quote in the ranker, so a local neighbour "
        "rank can differ from For You value"
    )
    for text in (skill, readme):
        assert stated in text, stated
        assert omitted in text, omitted
        assert "post video 25.0" in text
        assert differ in text, differ
        for pin in (
            "303c941a",
            "home-mixer/params/param.rs",
            "544-575",
            "583-588",
            "303c941ad2758d42e51c1224782d25782e9dcdb6",
        ):
            assert pin in text, pin


def test_docs_state_for_you_48h_cap():
    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    stated = (
        "For You drops candidates older than 48h, and the neighbour "
        "`--since`/`--until` window is not that cap"
    )
    for text in (skill, readme):
        assert stated in text, stated
        for pin in (
            "303c941a",
            "home-mixer/params/config.rs",
            "MAX_POST_AGE",
            "age_filter.rs",
            "17-29",
        ):
            assert pin in text, pin


def run_score(db):
    return subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--db",
            str(db),
            "--since",
            SINCE,
            "--until",
            UNTIL,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_help_names_both_lists():
    completed = subprocess.run(
        [sys.executable, str(TOOL), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    for phrase in ("standalone_originals", "non_reposts", "unknown_posts"):
        assert phrase in completed.stdout, phrase


def test_skill_names_both_lists():
    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    for phrase in (
        "`standalone_originals` ranks engagement on posts whose `reference_type` is `none`",
        "`non_reposts` ranks engagement on every post with `is_repost` 0",
        "`unknown_posts` counts in-window posts with `is_repost` 0 whose `reference_type` is null",
        "When the database has no `reference_type` column, every in-window non-repost is unknown",
        "Unknown posts are left out of `standalone_originals` and included in `non_reposts`",
    ):
        assert phrase in skill, phrase


def test_originals_omit_replies_quotes_and_unknown(tmp_path):
    db = tmp_path / "xtend.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    add_account(conn, "sample_owner", "1000")
    add_account(conn, "sample_user_a", "1101")
    add_account(conn, "sample_user_b", "1102")
    add_account(conn, "sample_user_c", "1103")
    add_account(conn, "sample_user_d", "1104")
    add_account(conn, "sample_user_e", "1105")
    add_account(conn, "sample_user_f", "1106")
    created = "2026-01-02T00:00:00.000Z"
    add_post(conn, "5001", created, 0, "none")
    add_post(conn, "5002", created, 0, "reply")
    add_post(conn, "5003", created, 0, "quote")
    add_post(conn, "5004", created, 0, None)
    add_post(conn, "5005", created, 1, "none")
    add_post(conn, "5006", "2026-01-10T00:00:00.000Z", 0, None)
    add_engagement(conn, "5001", "1101", "like")
    add_engagement(conn, "5002", "1102", "reply", "8001")
    add_engagement(conn, "5003", "1103", "quote", "8002")
    add_engagement(conn, "5004", "1104", "like")
    add_engagement(conn, "5005", "1105", "like")
    add_engagement(conn, "5006", "1101", "like")
    add_engagement(conn, "5001", "1106", "like")
    add_engagement(conn, "5002", "1106", "reply", "8003")
    conn.commit()
    conn.close()

    before = db.read_bytes()
    completed = run_score(db)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert list(payload) == [
        "since",
        "until",
        "weights",
        "reply_cap",
        "unknown_posts",
        "standalone_originals",
        "non_reposts",
    ], payload
    assert payload["unknown_posts"] == 1
    assert [(row["x_user_id"], row["score"]) for row in payload["standalone_originals"]] == [
        ("1101", 0.708),
        ("1106", 0.708),
    ]
    assert [(row["x_user_id"], row["score"], row["likes"], row["quotes"], row["replies"]) for row in payload["non_reposts"]] == [
        ("1103", 7.0, 0, 1, 0),
        ("1106", 5.708, 1, 0, 1),
        ("1102", 5.0, 0, 0, 1),
        ("1101", 0.708, 1, 0, 0),
        ("1104", 0.708, 1, 0, 0),
    ]
    assert db.read_bytes() == before


def test_missing_reference_column_counts_as_unknown(tmp_path):
    db = tmp_path / "xtend.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY,
            handle TEXT NOT NULL,
            x_user_id TEXT NOT NULL UNIQUE,
            follows_me INTEGER NOT NULL DEFAULT 0,
            i_follow INTEGER NOT NULL DEFAULT 0,
            verified INTEGER DEFAULT 0,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            x_post_id TEXT NOT NULL UNIQUE,
            account_id INTEGER NOT NULL REFERENCES accounts (id),
            text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            is_repost INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE engagements (
            id INTEGER PRIMARY KEY,
            post_id INTEGER NOT NULL REFERENCES posts (id),
            account_id INTEGER NOT NULL REFERENCES accounts (id),
            kind TEXT NOT NULL,
            source_post_id TEXT
        );
        """
    )
    conn.execute(
        """
        INSERT INTO accounts (
            handle, x_user_id, follows_me, i_follow, verified, first_seen, last_seen
        ) VALUES ('sample_owner', '1000', 0, 0, 0, '2026-01-01', '2026-01-01')
        """
    )
    conn.execute(
        """
        INSERT INTO accounts (
            handle, x_user_id, follows_me, i_follow, verified, first_seen, last_seen
        ) VALUES ('sample_user_a', '1101', 0, 0, 0, '2026-01-01', '2026-01-01')
        """
    )
    conn.execute(
        """
        INSERT INTO accounts (
            handle, x_user_id, follows_me, i_follow, verified, first_seen, last_seen
        ) VALUES ('sample_user_e', '1105', 0, 0, 0, '2026-01-01', '2026-01-01')
        """
    )
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost)
        VALUES ('5001', 1, 'Synthetic post.', '2026-01-02T00:00:00.000Z', 0)
        """
    )
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost)
        VALUES ('5005', 1, 'Synthetic repost.', '2026-01-02T00:00:00.000Z', 1)
        """
    )
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost)
        VALUES ('5006', 1, 'Synthetic later post.', '2026-01-10T00:00:00.000Z', 0)
        """
    )
    conn.execute(
        """
        INSERT INTO engagements (post_id, account_id, kind)
        VALUES (1, 2, 'like')
        """
    )
    conn.execute(
        """
        INSERT INTO engagements (post_id, account_id, kind)
        VALUES (2, 3, 'like')
        """
    )
    conn.execute(
        """
        INSERT INTO engagements (post_id, account_id, kind)
        VALUES (3, 2, 'like')
        """
    )
    conn.commit()
    conn.close()

    before = db.read_bytes()
    completed = run_score(db)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert list(payload) == [
        "since",
        "until",
        "weights",
        "reply_cap",
        "unknown_posts",
        "standalone_originals",
        "non_reposts",
    ], payload
    assert payload["unknown_posts"] == 1
    assert payload["standalone_originals"] == []
    assert [(row["x_user_id"], row["score"], row["likes"]) for row in payload["non_reposts"]] == [
        ("1101", 0.708, 1)
    ]
    assert db.read_bytes() == before


def write_json(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_ingested_reply_and_quote_stay_out_of_originals(tmp_path):
    posts = tmp_path / "posts.json"
    write_json(
        posts,
        {
            "data": [
                {
                    "id": "6001",
                    "text": "Synthetic post.",
                    "author_id": "1000",
                    "created_at": "2026-01-03T15:04:05.000Z",
                },
                {
                    "id": "6002",
                    "text": "Synthetic reply.",
                    "author_id": "1000",
                    "created_at": "2026-01-03T16:04:05.000Z",
                    "referenced_tweets": [{"type": "replied_to", "id": "7001"}],
                },
                {
                    "id": "6003",
                    "text": "Synthetic quote.",
                    "author_id": "1000",
                    "created_at": "2026-01-03T17:04:05.000Z",
                    "referenced_tweets": [{"type": "quoted", "id": "7002"}],
                },
            ],
            "includes": {
                "users": [
                    {"id": "1000", "username": "sample_owner", "verified": False}
                ]
            },
        },
    )
    db = tmp_path / "xtend.db"
    ingest = ROOT / "tools" / "ingest_posts.py"
    write_json(
        tmp_path / "like.json",
        {
            "data": [{"id": "1201", "username": "sample_user_a", "verified": False}],
            "meta": {"result_count": 1},
        },
    )
    write_json(
        tmp_path / "reply.json",
        {
            "data": [
                {
                    "id": "8001",
                    "text": "Synthetic reply from another account.",
                    "author_id": "1202",
                    "created_at": "2026-01-04T00:00:00.000Z",
                    "referenced_tweets": [{"type": "replied_to", "id": "6002"}],
                }
            ],
            "includes": {
                "users": [{"id": "1202", "username": "sample_user_b", "verified": False}]
            },
        },
    )
    write_json(
        tmp_path / "quote.json",
        {
            "data": [
                {
                    "id": "8002",
                    "text": "Synthetic quote from another account.",
                    "author_id": "1203",
                    "created_at": "2026-01-04T00:00:00.000Z",
                    "referenced_tweets": [{"type": "quoted", "id": "6003"}],
                }
            ],
            "includes": {
                "users": [{"id": "1203", "username": "sample_user_c", "verified": False}]
            },
        },
    )
    commands = [
        [sys.executable, str(ingest), "--db", str(db), "--file", str(posts), "--kind", "posts", "--owner", "1000", "--date", "2026-01-03"],
        [sys.executable, str(ingest), "--db", str(db), "--file", str(tmp_path / "like.json"), "--kind", "like", "--post", "6001", "--date", "2026-01-03"],
        [sys.executable, str(ingest), "--db", str(db), "--file", str(tmp_path / "reply.json"), "--kind", "reply", "--post", "6002", "--date", "2026-01-03"],
        [sys.executable, str(ingest), "--db", str(db), "--file", str(tmp_path / "quote.json"), "--kind", "quote", "--post", "6003", "--date", "2026-01-03"],
    ]
    for command in commands:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        assert completed.returncode == 0, completed.stderr
    completed = run_score(db)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert list(payload) == [
        "since",
        "until",
        "weights",
        "reply_cap",
        "unknown_posts",
        "standalone_originals",
        "non_reposts",
    ], payload
    assert payload["unknown_posts"] == 0
    assert [(row["x_user_id"], row["score"]) for row in payload["standalone_originals"]] == [
        ("1201", 0.708)
    ]
    assert [(row["x_user_id"], row["score"]) for row in payload["non_reposts"]] == [
        ("1203", 7.0),
        ("1202", 5.0),
        ("1201", 0.708),
    ]


def user_page(users):
    return {
        "data": [
            {
                "id": user_id,
                "username": handle,
                "name": handle,
                "description": "Synthetic account used in tests.",
                "verified": False,
                "public_metrics": {
                    "followers_count": 1,
                    "following_count": 1,
                    "tweet_count": 1,
                    "listed_count": 0,
                },
            }
            for user_id, handle in users
        ],
        "meta": {"result_count": len(users)},
    }


def test_skill_says_reports_are_not_count_penalties():
    line = (
        'A received report or "not interested" is not a count penalty: '
        "X's negative signals scale a predicted probability, they are not counts."
    )
    skill = (ROOT / "skills" / "score-neighbours" / "SKILL.md").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert line in skill
    assert line in readme


def test_muted_and_blocked_accounts_are_absent_from_ranking(tmp_path):
    posts = tmp_path / "posts.json"
    reply = tmp_path / "reply.json"
    quote = tmp_path / "quote.json"
    like = tmp_path / "like.json"
    muted = tmp_path / "muted.json"
    blocked = tmp_path / "blocked.json"
    write_json(
        posts,
        {
            "data": [
                {
                    "id": "2001",
                    "text": "Synthetic post.",
                    "author_id": "1000",
                    "created_at": "2026-01-03T15:04:05.000Z",
                }
            ],
            "includes": {
                "users": [
                    {"id": "1000", "username": "sample_owner", "verified": False}
                ]
            },
        },
    )
    write_json(
        reply,
        {
            "data": [
                {
                    "id": "3101",
                    "text": "Synthetic reply.",
                    "author_id": "1001",
                    "created_at": "2026-01-03T16:00:00.000Z",
                    "referenced_tweets": [{"type": "replied_to", "id": "2001"}],
                }
            ],
            "includes": {
                "users": [
                    {"id": "1001", "username": "sample_user_1", "verified": False}
                ]
            },
        },
    )
    write_json(
        quote,
        {
            "data": [
                {
                    "id": "3201",
                    "text": "Synthetic quote.",
                    "author_id": "1002",
                    "created_at": "2026-01-03T17:00:00.000Z",
                    "referenced_tweets": [{"type": "quoted", "id": "2001"}],
                }
            ],
            "includes": {
                "users": [
                    {"id": "1002", "username": "sample_user_2", "verified": False}
                ]
            },
        },
    )
    write_json(like, user_page([("1003", "sample_user_3")]))
    write_json(muted, user_page([("1001", "sample_user_1")]))
    write_json(blocked, user_page([("1002", "sample_user_2")]))

    db = tmp_path / "xtend.db"
    ingest_posts = ROOT / "tools" / "ingest_posts.py"
    ingest_followers = ROOT / "tools" / "ingest_followers.py"
    commands = [
        [sys.executable, str(ingest_posts), "--db", str(db), "--file", str(posts), "--kind", "posts", "--owner", "1000", "--date", "2026-01-03"],
        [sys.executable, str(ingest_posts), "--db", str(db), "--file", str(reply), "--kind", "reply", "--post", "2001", "--date", "2026-01-03"],
        [sys.executable, str(ingest_posts), "--db", str(db), "--file", str(quote), "--kind", "quote", "--post", "2001", "--date", "2026-01-03"],
        [sys.executable, str(ingest_posts), "--db", str(db), "--file", str(like), "--kind", "like", "--post", "2001", "--date", "2026-01-03"],
    ]
    for command in commands:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        assert completed.returncode == 0, completed.stderr

    before = run_score(db)
    assert before.returncode == 0, before.stderr
    before_payload = json.loads(before.stdout)
    ranked_before = [
        (row["rank"], row["x_user_id"], row["handle"], row["score"])
        for row in before_payload["standalone_originals"]
    ]
    assert ranked_before == [
        (1, "1002", "sample_user_2", 7.0),
        (2, "1001", "sample_user_1", 5.0),
        (3, "1003", "sample_user_3", 0.708),
    ]
    assert [
        (row["rank"], row["x_user_id"], row["score"])
        for row in before_payload["non_reposts"]
    ] == [(rank, user_id, score) for rank, user_id, _handle, score in ranked_before]

    for list_kind, path in (("muted", muted), ("blocked", blocked)):
        completed = subprocess.run(
            [
                sys.executable,
                str(ingest_followers),
                "--db",
                str(db),
                "--file",
                str(path),
                "--list",
                list_kind,
                "--date",
                "2026-01-04",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr

    conn = sqlite3.connect(db)
    flags = conn.execute(
        """
        SELECT x_user_id, i_muted, i_blocked
        FROM accounts ORDER BY x_user_id
        """
    ).fetchall()
    conn.close()
    assert flags == [
        ("1000", 0, 0),
        ("1001", 1, 0),
        ("1002", 0, 1),
        ("1003", 0, 0),
    ]

    after_bytes = db.read_bytes()
    after = run_score(db)
    assert after.returncode == 0, after.stderr
    after_payload = json.loads(after.stdout)
    expected = [(1, "1003", "sample_user_3", 0.708)]
    assert [
        (row["rank"], row["x_user_id"], row["handle"], row["score"])
        for row in after_payload["standalone_originals"]
    ] == expected
    assert [
        (row["rank"], row["x_user_id"], row["handle"], row["score"])
        for row in after_payload["non_reposts"]
    ] == expected
    assert "1001" not in after.stdout
    assert "1002" not in after.stdout
    assert "sample_user_1" not in after.stdout
    assert "sample_user_2" not in after.stdout
    assert db.read_bytes() == after_bytes

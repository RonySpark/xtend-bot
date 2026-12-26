import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "stranger_audit.py"
SCHEMA = ROOT / "schema.sql"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "stranger_audit_timeline.json"
sys.path.insert(0, str(ROOT / "tools"))
import stranger_audit  # noqa: E402


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def metrics(**overrides):
    base = {
        "impression_count": 10,
        "like_count": 1,
        "reply_count": 0,
        "retweet_count": 0,
        "quote_count": 0,
        "bookmark_count": 0,
    }
    base.update(overrides)
    return base


def standalone_post(pid, created_at, text, **metric_overrides):
    return {
        "id": pid,
        "text": text,
        "created_at": created_at,
        "public_metrics": metrics(**metric_overrides),
    }


def base_payload():
    return {
        "profile": {
            "username": "example_creator",
            "name": "Example Creator",
            "description": "Synthetic bio used only in tests.",
            "public_metrics": {"followers_count": 12, "following_count": 8},
        },
        "posts": [
            standalone_post("4001", "2026-01-04T00:00:00.000Z", "Newest standalone post."),
            standalone_post("4002", "2026-01-03T00:00:00.000Z", "Older standalone post."),
        ],
    }


def run_cli(args, check=False):
    completed = subprocess.run(
        [sys.executable, str(TOOL), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if check:
        assert completed.returncode == 0, completed.stderr
    return completed


def test_nested_profile_data_is_unwrapped():
    payload = load_fixture()
    cleaned = stranger_audit.clean_export(payload)
    assert cleaned["profile"]["username"] == "example_creator"
    assert cleaned["profile"]["name"] == "Example Creator"
    assert cleaned["profile"]["description"] == "Synthetic bio used only in tests."
    assert cleaned["profile"]["public_metrics"]["followers_count"] == 12
    assert cleaned["profile"]["public_metrics"]["following_count"] == 8
    assert cleaned["pinned_post"]["id"] == "3001"
    assert cleaned["pinned_post"]["text"] == "Pinned synthetic post for the stranger audit."
    assert cleaned["pinned_post"]["metrics"]["views"] == 40


def test_flat_profile_dict_is_accepted():
    payload = base_payload()
    cleaned = stranger_audit.clean_export(payload)
    assert cleaned["profile"]["username"] == "example_creator"
    assert cleaned["pinned_post"] is None


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda p: p["profile"].__setitem__("description", ""), "profile.description"),
        (lambda p: p["profile"].pop("description"), "profile.description"),
        (lambda p: p["profile"].__setitem__("username", ""), "profile.username"),
        (lambda p: p["profile"].__setitem__("name", "  "), "profile.name"),
        (
            lambda p: p["profile"]["public_metrics"].pop("followers_count"),
            "profile.public_metrics.followers_count",
        ),
        (
            lambda p: p["profile"].__setitem__("public_metrics", {}),
            "profile.public_metrics.followers_count",
        ),
    ],
)
def test_missing_profile_fields_fail_loudly(mutate, message):
    payload = base_payload()
    mutate(payload)
    with pytest.raises(ValueError, match=message):
        stranger_audit.clean_export(payload)


def test_missing_pinned_post_fails_when_id_is_set():
    payload = base_payload()
    payload["profile"]["pinned_post_id"] = "3999"
    with pytest.raises(ValueError, match="pinned post 3999 is missing"):
        stranger_audit.clean_export(payload)


def test_reply_stripped_via_referenced_tweets():
    payload = base_payload()
    payload["posts"].append(
        {
            "id": "4101",
            "text": "Reply via referenced_tweets.",
            "created_at": "2026-01-02T00:00:00.000Z",
            "referenced_tweets": [{"type": "replied_to", "id": "4001"}],
            "public_metrics": metrics(),
        }
    )
    cleaned = stranger_audit.clean_export(payload)
    assert [post["id"] for post in cleaned["posts"]] == ["4001", "4002"]
    assert cleaned["dropped_replies"] == 1


def test_reply_stripped_via_in_reply_to_user_id():
    payload = base_payload()
    payload["posts"].append(
        {
            "id": "4102",
            "text": "Reply via in_reply_to_user_id.",
            "created_at": "2026-01-02T00:00:00.000Z",
            "in_reply_to_user_id": "1000",
            "public_metrics": metrics(),
        }
    )
    cleaned = stranger_audit.clean_export(payload)
    assert [post["id"] for post in cleaned["posts"]] == ["4001", "4002"]
    assert cleaned["dropped_replies"] == 1


def test_reply_stripped_via_conversation_id():
    payload = base_payload()
    payload["posts"].append(
        {
            "id": "4103",
            "text": "Reply via conversation_id.",
            "created_at": "2026-01-02T00:00:00.000Z",
            "conversation_id": "4001",
            "public_metrics": metrics(),
        }
    )
    cleaned = stranger_audit.clean_export(payload)
    assert [post["id"] for post in cleaned["posts"]] == ["4001", "4002"]
    assert cleaned["dropped_replies"] == 1


def test_reply_stripped_via_reply_metadata_lookups():
    payload = base_payload()
    payload["posts"].append(
        standalone_post("4104", "2026-01-02T00:00:00.000Z", "Looks standalone until lookup.")
    )
    payload["reply_metadata_lookups"] = {"4104": {"is_reply": True}}
    cleaned = stranger_audit.clean_export(payload)
    assert [post["id"] for post in cleaned["posts"]] == ["4001", "4002"]
    assert cleaned["dropped_replies"] == 1


def test_superseded_edit_drafts_are_dropped():
    payload = base_payload()
    payload["posts"] = [
        {
            "id": "4201",
            "text": "Draft before the edit.",
            "created_at": "2026-01-04T00:00:00.000Z",
            "edit_history_tweet_ids": ["4201", "4202"],
            "public_metrics": metrics(impression_count=8, like_count=1),
        },
        {
            "id": "4202",
            "text": "Latest edited post.",
            "created_at": "2026-01-04T00:01:00.000Z",
            "edit_history_tweet_ids": ["4201", "4202"],
            "public_metrics": metrics(impression_count=20, like_count=3),
        },
    ]
    cleaned = stranger_audit.clean_export(payload)
    assert [post["id"] for post in cleaned["posts"]] == ["4202"]
    assert cleaned["posts"][0]["text"] == "Latest edited post."
    assert cleaned["dropped_superseded_edits"] == 1


def test_note_tweet_and_note_post_full_text_are_kept():
    payload = base_payload()
    payload["posts"] = [
        {
            "id": "4301",
            "text": "Truncated note_tweet preview...",
            "note_tweet": {"text": "Full note_tweet body that must survive cleaning."},
            "created_at": "2026-01-04T00:00:00.000Z",
            "public_metrics": metrics(),
        },
        {
            "id": "4302",
            "text": "Truncated note_post preview...",
            "note_post": {"text": "Full note_post body that must survive cleaning."},
            "created_at": "2026-01-03T00:00:00.000Z",
            "public_metrics": metrics(),
        },
    ]
    cleaned = stranger_audit.clean_export(payload)
    assert cleaned["posts"][0]["text"] == "Full note_tweet body that must survive cleaning."
    assert cleaned["posts"][1]["text"] == "Full note_post body that must survive cleaning."


def test_exact_stats_across_all_slices():
    payload = load_fixture()
    cleaned = stranger_audit.clean_export(payload, recent=2)
    stats = cleaned["stats"]

    assert [post["id"] for post in cleaned["posts"]] == ["3101", "3102", "3103", "3104"]
    assert cleaned["dropped_replies"] == 1
    assert cleaned["posts"][1]["quoted"] == (
        "@quoted_author: Quoted synthetic post from another author."
    )
    assert cleaned["posts"][1]["media_types"] == ["photo"]
    assert cleaned["posts"][2]["media_types"] == ["video"]
    assert cleaned["posts"][2]["text"].startswith("This is the full untruncated long post")

    assert stats["all"] == {
        "count": 4,
        "total_views": 360,
        "median_views": 75.0,
        "mean_views": 90.0,
        "max_views": 200,
        "likes": 16,
        "like_view_pct": 4.44,
        "replies": 3,
        "reposts": 1,
        "quotes": 1,
        "bookmarks": 5,
        "bookmark_view_pct": 1.39,
    }
    assert stats["recent"] == {
        "count": 2,
        "total_views": 150,
        "median_views": 75.0,
        "mean_views": 75.0,
        "max_views": 100,
        "likes": 15,
        "like_view_pct": 10.0,
        "replies": 2,
        "reposts": 1,
        "quotes": 1,
        "bookmarks": 4,
        "bookmark_view_pct": 2.67,
    }
    assert stats["originals"]["count"] == 3
    assert stats["originals"]["total_views"] == 310
    assert stats["originals"]["median_views"] == 100
    assert stats["originals"]["mean_views"] == 103.33
    assert stats["originals"]["likes"] == 11
    assert stats["originals"]["like_view_pct"] == 3.55
    assert stats["quotes"]["count"] == 1
    assert stats["quotes"]["total_views"] == 50
    assert stats["quotes"]["likes"] == 5
    assert stats["with_media"]["count"] == 2
    assert stats["with_media"]["total_views"] == 250
    assert stats["with_media"]["median_views"] == 125.0
    assert stats["text_only"]["count"] == 2
    assert stats["text_only"]["total_views"] == 110
    assert stats["short"]["count"] == 2
    assert stats["medium"]["count"] == 1
    assert stats["long"]["count"] == 1
    assert stats["zero_engagement"] == {
        "zero_likes": 1,
        "zero_replies": 2,
        "zero_shares": 3,
        "zero_bookmarks": 2,
        "zero_all_engagement": 1,
    }


def test_at_prefixed_standalone_post_fails_clean_assertions():
    payload = base_payload()
    payload["posts"].append(
        standalone_post("4401", "2026-01-02T00:00:00.000Z", "@leftover mention post")
    )
    with pytest.raises(ValueError, match="@-prefixed standalone posts remaining"):
        stranger_audit.clean_export(payload)


def test_build_cli_end_to_end(tmp_path):
    prompt_path = tmp_path / "audit-prompt.md"
    json_path = tmp_path / "clean-posts.json"
    completed = run_cli(
        [
            "build",
            str(FIXTURE),
            "--out-prompt",
            str(prompt_path),
            "--out-json",
            str(json_path),
            "--recent",
            "2",
        ],
        check=True,
    )
    summary = json.loads(completed.stdout)
    assert summary["posts"] == 4
    assert summary["dropped_replies"] == 1
    assert summary["dropped_superseded_edits"] == 0
    assert summary["pinned_post_id"] == "3001"

    prompt = prompt_path.read_text(encoding="utf-8")
    assert "@example_creator" in prompt
    assert "Synthetic bio used only in tests." in prompt
    assert "Pinned synthetic post for the stranger audit." in prompt
    assert "Lens A: last 2 Posts-tab posts" in prompt
    assert "Lens B: remaining Posts-tab posts" in prompt
    assert "This is the full untruncated long post text" in prompt
    assert "@quoted_author: Quoted synthetic post from another author." in prompt
    assert "https://x.com/example_creator/status/3101" in prompt
    assert "@someone this is a reply" not in prompt

    cleaned = json.loads(json_path.read_text(encoding="utf-8"))
    assert [post["id"] for post in cleaned["posts"]] == ["3101", "3102", "3103", "3104"]
    assert cleaned["stats"]["all"]["count"] == 4


def test_build_cli_missing_bio_exits_nonzero(tmp_path):
    payload = load_fixture()
    payload["profile"]["data"]["description"] = ""
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(payload), encoding="utf-8")
    completed = run_cli(
        ["build", str(bad), "--out-prompt", str(tmp_path / "out.md")]
    )
    assert completed.returncode != 0
    assert "profile.description" in completed.stderr


def test_verify_cli_pass_and_fail_on_hallucinated_ids(tmp_path):
    json_path = tmp_path / "clean-posts.json"
    prompt_path = tmp_path / "audit-prompt.md"
    run_cli(
        [
            "build",
            str(FIXTURE),
            "--out-prompt",
            str(prompt_path),
            "--out-json",
            str(json_path),
        ],
        check=True,
    )

    good_report = tmp_path / "good-report.md"
    good_report.write_text(
        "\n".join(
            [
                "Pinned: https://x.com/example_creator/status/3001",
                "Recent: https://twitter.com/example_creator/status/3101",
                "Quote: x.com/example_creator/status/3102",
            ]
        ),
        encoding="utf-8",
    )
    passed = run_cli(["verify", str(json_path), str(good_report)])
    assert passed.returncode == 0
    assert passed.stdout.strip() == "cited 3 URLs; 3 known post ids"

    bad_report = tmp_path / "bad-report.md"
    bad_report.write_text(
        "\n".join(
            [
                "Known: https://x.com/example_creator/status/3101",
                "Fake: https://x.com/example_creator/status/999999",
                "Also fake: https://twitter.com/example_creator/status/888888",
            ]
        ),
        encoding="utf-8",
    )
    failed = run_cli(["verify", str(json_path), str(bad_report)])
    assert failed.returncode != 0
    assert "unknown post ids: 999999, 888888" in failed.stderr


def test_verify_accepts_pinned_id_absent_from_posts_list():
    cleaned = stranger_audit.clean_export(load_fixture())
    assert "3001" not in {post["id"] for post in cleaned["posts"]}
    result = stranger_audit.verify_report(
        cleaned, "See https://x.com/example_creator/status/3001"
    )
    assert result["unknown_ids"] == []
    assert result["cited"] == 1


def add_account(
    conn,
    handle,
    x_user_id,
    follows_me=0,
    i_follow=0,
    i_muted=0,
    i_blocked=0,
    followers_count=None,
    description=None,
):
    names = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
    columns = ["handle", "x_user_id", "follows_me", "i_follow", "first_seen", "last_seen"]
    values = [handle, x_user_id, follows_me, i_follow, "2026-01-01", "2026-01-01"]
    optional = {
        "i_muted": i_muted,
        "i_blocked": i_blocked,
        "followers_count": followers_count,
        "description": description,
        "verified": 0,
    }
    for name, value in optional.items():
        if name in names:
            columns.append(name)
            values.append(value)
    placeholders = ", ".join("?" for _ in columns)
    conn.execute(
        f"INSERT INTO accounts ({', '.join(columns)}) VALUES ({placeholders})",
        values,
    )


def add_post(conn, x_post_id, created_at, text, is_quote=False):
    names = {row[1] for row in conn.execute("PRAGMA table_info(posts)")}
    if "reference_type" in names:
        conn.execute(
            """
            INSERT INTO posts (
                x_post_id, account_id, text, created_at, is_repost, reference_type
            ) VALUES (?, 1, ?, ?, 0, ?)
            """,
            (x_post_id, text, created_at, "quote" if is_quote else "none"),
        )
        return
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost)
        VALUES (?, 1, ?, ?, 0)
        """,
        (x_post_id, text, created_at),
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


def write_clean_posts(path, posts, pinned=None):
    payload = {
        "profile": {
            "username": "sample_owner",
            "name": "Sample Owner",
            "description": "Synthetic owner bio.",
            "public_metrics": {"followers_count": 4, "following_count": 3},
            "pinned_post_id": None if pinned is None else pinned["id"],
            "id": "1000",
        },
        "pinned_post": pinned,
        "posts": posts,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return payload


def clean_post(pid, created_at, text, is_quote=False):
    return {
        "id": pid,
        "created_at": created_at,
        "text": text,
        "url": f"https://x.com/sample_owner/status/{pid}",
        "is_quote": is_quote,
        "media_types": [],
        "quoted": None,
        "metrics": {
            "views": 10,
            "likes": 1,
            "replies": 0,
            "reposts": 0,
            "quotes": 0,
            "bookmarks": 0,
        },
        "char_length": len(text),
        "length_bucket": "short",
    }


def open_store(path, older=False):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    if older:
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
            CREATE TABLE list_members (
                id INTEGER PRIMARY KEY,
                list_id TEXT NOT NULL,
                account_id INTEGER NOT NULL REFERENCES accounts (id),
                UNIQUE (list_id, account_id)
            );
            """
        )
    else:
        conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


def build_audience_store(path, older=False):
    conn = open_store(path, older=older)
    add_account(conn, "sample_owner", "1000")
    add_account(
        conn,
        "sample_user_1",
        "1001",
        follows_me=1,
        i_follow=1,
        followers_count=11,
        description="Synthetic mutual bio.",
    )
    add_account(
        conn,
        "sample_user_2",
        "1002",
        follows_me=1,
        i_follow=0,
        followers_count=8,
        description="Synthetic follower bio.",
    )
    add_account(
        conn,
        "sample_user_3",
        "1003",
        follows_me=0,
        i_follow=1,
        followers_count=5,
        description="Synthetic following bio.",
    )
    add_account(
        conn,
        "sample_user_4",
        "1004",
        follows_me=0,
        i_follow=0,
        followers_count=2,
        description="Synthetic outsider bio.",
    )
    add_account(conn, "sample_user_5", "1005", i_muted=1)
    add_account(conn, "sample_user_6", "1006", i_blocked=1)
    add_post(conn, "5001", "2026-01-04T00:00:00.000Z", "Matched original post.")
    add_post(
        conn,
        "5002",
        "2026-01-03T00:00:00.000Z",
        "Matched quote post.",
        is_quote=True,
    )
    add_engagement(conn, "5001", "1001", "like")
    for source_id in ("6101", "6102", "6103", "6104"):
        add_engagement(conn, "5001", "1002", "reply", source_id)
    add_engagement(conn, "5001", "1003", "quote", "6201")
    add_engagement(conn, "5002", "1004", "like")
    add_engagement(conn, "5001", "1005", "like")
    add_engagement(conn, "5001", "1006", "reply", "6301")
    add_engagement(conn, "5001", "1000", "like")
    conn.execute(
        "INSERT INTO list_members (list_id, account_id) VALUES (?, ?)",
        ("sample-neighbours", account_row(conn, "1003")),
    )
    conn.commit()
    conn.close()


def audience_clean_posts():
    return [
        clean_post("5001", "2026-01-04T00:00:00.000Z", "Matched original post."),
        clean_post(
            "5002",
            "2026-01-03T00:00:00.000Z",
            "Matched quote post.",
            is_quote=True,
        ),
        clean_post("5003", "2026-01-02T00:00:00.000Z", "Unmatched clean post."),
    ]


def run_audience(clean_path, db_path, extra=None):
    args = ["audience", str(clean_path), "--db", str(db_path)]
    if extra:
        args.extend(extra)
    return run_cli(args)


def expected_audience_summary():
    return {
        "clean_posts_total": 3,
        "matched_in_db": 2,
        "posts_with_engagements": 2,
        "unmatched_in_db": 1,
        "distinct_engagers": 4,
        "weighted_score": 23.416,
        "segments": {
            "good_neighbours": {
                "distinct_engagers": 3,
                "weighted_score": 22.708,
                "share": 0.97,
            },
            "mutual": {
                "distinct_engagers": 1,
                "weighted_score": 0.708,
                "share": 0.03,
            },
            "follower_only": {
                "distinct_engagers": 1,
                "weighted_score": 15.0,
                "share": 0.641,
            },
            "following_only": {
                "distinct_engagers": 1,
                "weighted_score": 7.0,
                "share": 0.299,
            },
            "outsider": {
                "distinct_engagers": 1,
                "weighted_score": 0.708,
                "share": 0.03,
            },
        },
    }


def test_audience_classifies_relationships_and_scores(tmp_path):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    neighbours = tmp_path / "neighbours.json"
    build_audience_store(db)
    write_clean_posts(clean_path, audience_clean_posts())
    neighbours.write_text(
        json.dumps(
            {
                "neighbours": [
                    {"id": "1001", "username": "sample_user_1"},
                    {"id": "1999", "username": "Sample_User_2"},
                ]
            }
        ),
        encoding="utf-8",
    )
    before = db.read_bytes()
    completed = run_audience(
        clean_path,
        db,
        ["--good-neighbours", str(neighbours), "--good-neighbours-list", "sample-neighbours"],
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["summary"] == expected_audience_summary()
    assert [row["id"] for row in payload["top_posts"]] == ["5001", "5002"]
    top = payload["top_posts"][0]
    assert top["url"] == "https://x.com/sample_owner/status/5001"
    assert top["kind"] == "original"
    assert top["distinct_engagers"] == 3
    assert top["weighted_score"] == 22.708
    assert top["good_neighbour_engagers"] == 3
    assert top["relationships"] == {
        "mutual": 1,
        "follower_only": 1,
        "following_only": 1,
        "outsider": 0,
    }
    assert [row["handle"] for row in top["engagers"]] == [
        "sample_user_2",
        "sample_user_3",
        "sample_user_1",
    ]
    assert top["engagers"][0]["replies"] == 3
    assert top["engagers"][0]["score"] == 15.0
    assert top["engagers"][1]["quotes"] == 1
    quote_post = payload["top_posts"][1]
    assert quote_post["kind"] == "quote"
    assert quote_post["weighted_score"] == 0.708
    ranks = [
        (
            row["rank"],
            row["x_user_id"],
            row["handle"],
            row["relationship"],
            row["is_good_neighbour"],
            row["score"],
            row["replies"],
            row["quotes"],
            row["likes"],
            row["posts_engaged"],
            row["post_ids"],
        )
        for row in payload["top_engagers"]
    ]
    assert ranks == [
        (1, "1002", "sample_user_2", "follower_only", True, 15.0, 3, 0, 0, 1, ["5001"]),
        (2, "1003", "sample_user_3", "following_only", True, 7.0, 0, 1, 0, 1, ["5001"]),
        (3, "1001", "sample_user_1", "mutual", True, 0.708, 0, 0, 1, 1, ["5001"]),
        (4, "1004", "sample_user_4", "outsider", False, 0.708, 0, 0, 1, 1, ["5002"]),
    ]
    assert payload["top_engagers"][0]["followers_count"] == 8
    assert payload["top_engagers"][0]["description"] == "Synthetic follower bio."
    handles = {row["handle"] for row in payload["top_engagers"]}
    assert "sample_user_5" not in handles
    assert "sample_user_6" not in handles
    assert "sample_owner" not in handles
    assert db.read_bytes() == before


def test_audience_matches_good_neighbours_from_flat_handles(tmp_path):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    neighbours = tmp_path / "neighbours.json"
    build_audience_store(db)
    write_clean_posts(clean_path, audience_clean_posts())
    neighbours.write_text(json.dumps(["SAMPLE_USER_4"]), encoding="utf-8")
    completed = run_audience(clean_path, db, ["--good-neighbours", str(neighbours)])
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    by_id = {row["x_user_id"]: row for row in payload["top_engagers"]}
    assert by_id["1004"]["is_good_neighbour"] is True
    assert by_id["1001"]["is_good_neighbour"] is False
    assert payload["summary"]["segments"]["good_neighbours"]["distinct_engagers"] == 1


def test_audience_reports_unmatched_coverage(tmp_path):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    build_audience_store(db)
    write_clean_posts(clean_path, audience_clean_posts())
    completed = run_audience(clean_path, db)
    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout)["summary"]
    assert summary["clean_posts_total"] == 3
    assert summary["matched_in_db"] == 2
    assert summary["unmatched_in_db"] == 1
    assert summary["posts_with_engagements"] == 2


def test_audience_reads_older_db_missing_optional_columns(tmp_path):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    build_audience_store(db, older=True)
    write_clean_posts(
        clean_path,
        [clean_post("5001", "2026-01-04T00:00:00.000Z", "Matched original post.")],
    )
    completed = run_audience(clean_path, db)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    handles = [row["handle"] for row in payload["top_engagers"]]
    assert "sample_user_5" in handles
    assert "sample_user_6" in handles
    assert payload["top_engagers"][0]["followers_count"] is None
    assert payload["top_engagers"][0]["description"] is None
    assert payload["summary"]["matched_in_db"] == 1
    assert payload["summary"]["distinct_engagers"] == 5


def test_audience_writes_json_and_markdown(tmp_path):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    out_json = tmp_path / "audience.json"
    out_md = tmp_path / "audience.md"
    neighbours = tmp_path / "neighbours.json"
    build_audience_store(db)
    write_clean_posts(clean_path, audience_clean_posts())
    neighbours.write_text(
        json.dumps([{"id": "1001", "username": "sample_user_1"}]),
        encoding="utf-8",
    )
    completed = run_audience(
        clean_path,
        db,
        [
            "--good-neighbours",
            str(neighbours),
            "--out-json",
            str(out_json),
            "--out-md",
            str(out_md),
        ],
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == ""
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["summary"]["distinct_engagers"] == 4
    markdown = out_md.read_text(encoding="utf-8")
    assert "Coverage" in markdown
    assert "Audience mix" in markdown
    assert "Top engaged posts" in markdown
    assert "Top engaging accounts" in markdown
    assert "sample_user_1" in markdown
    assert "Good Neighbour" in markdown
    assert "Synthetic mutual bio." in markdown
    assert "5003" not in markdown or "unmatched" in markdown.lower()


def test_audience_includes_pinned_post_once(tmp_path):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    build_audience_store(db)
    pinned = clean_post("5002", "2026-01-03T00:00:00.000Z", "Matched quote post.", True)
    write_clean_posts(
        clean_path,
        [clean_post("5001", "2026-01-04T00:00:00.000Z", "Matched original post.")],
        pinned=pinned,
    )
    completed = run_audience(clean_path, db)
    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout)["summary"]
    assert summary["clean_posts_total"] == 2
    assert summary["matched_in_db"] == 2


@pytest.mark.parametrize(
    "extra, setup, message",
    [
        ([], "missing-clean", "file not found"),
        ([], "bad-clean-json", "not valid JSON"),
        ([], "bad-clean-shape", "clean posts JSON"),
        ([], "missing-db", "database not found"),
        (["--good-neighbours", "MISSING"], "bad-neighbours", "not valid JSON"),
        (["--top-posts", "0"], "ok", "--top-posts"),
        (["--top-engagers", "-1"], "ok", "--top-engagers"),
    ],
)
def test_audience_cli_errors_write_no_partial_files(tmp_path, extra, setup, message):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    out_json = tmp_path / "audience.json"
    out_md = tmp_path / "audience.md"
    neighbours = tmp_path / "neighbours.json"
    build_audience_store(db)
    write_clean_posts(clean_path, audience_clean_posts())
    args_extra = list(extra)
    if setup == "missing-clean":
        clean_path = tmp_path / "missing-clean.json"
    elif setup == "bad-clean-json":
        clean_path.write_text("{", encoding="utf-8")
    elif setup == "bad-clean-shape":
        clean_path.write_text(json.dumps({"posts": "nope"}), encoding="utf-8")
    elif setup == "missing-db":
        db = tmp_path / "missing.db"
    elif setup == "bad-neighbours":
        neighbours.write_text("{", encoding="utf-8")
        args_extra = ["--good-neighbours", str(neighbours)]
    completed = run_audience(
        clean_path,
        db,
        args_extra + ["--out-json", str(out_json), "--out-md", str(out_md)],
    )
    assert completed.returncode == 1
    assert message in completed.stderr
    assert not out_json.exists()
    assert not out_md.exists()


def test_audience_deduplicates_quotes_by_source_post_id(tmp_path):
    db = tmp_path / "xtend.db"
    clean_path = tmp_path / "clean-posts.json"
    conn = open_store(db, older=True)
    add_account(conn, "sample_owner", "1000")
    add_account(conn, "sample_user_1", "1001", follows_me=1, i_follow=1)
    add_post(conn, "5001", "2026-01-04T00:00:00.000Z", "Matched original post.")
    add_engagement(conn, "5001", "1001", "quote", "6201")
    add_engagement(conn, "5001", "1001", "quote", "6201")
    conn.commit()
    conn.close()
    write_clean_posts(
        clean_path,
        [clean_post("5001", "2026-01-04T00:00:00.000Z", "Matched original post.")],
    )
    completed = run_audience(clean_path, db)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["top_engagers"][0]["quotes"] == 1
    assert payload["top_engagers"][0]["score"] == 7.0
    assert payload["summary"]["weighted_score"] == 7.0


def test_audience_help_lists_flags():
    completed = run_cli(["audience", "--help"])
    assert completed.returncode == 0, completed.stderr
    for flag in (
        "--db",
        "--good-neighbours",
        "--good-neighbours-list",
        "--top-posts",
        "--top-engagers",
        "--out-json",
        "--out-md",
    ):
        assert flag in completed.stdout


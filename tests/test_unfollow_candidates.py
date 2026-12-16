import ast
import csv
import json
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import unfollow_candidates  # noqa: E402
from test_ingest_followers import DAY1, run_ingest  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ROUNDS = ROOT / "tools" / "unfollow_candidates.py"
LOADER = ROOT / "tools" / "load_last_posts.py"
INGEST = ROOT / "tools" / "ingest_followers.py"
LINT = ROOT / "tools" / "db_lint.py"
EXAMPLE = ROOT / "config.example.json"
AS_OF = "2026-12-16"
FORBIDDEN_IMPORTS = {
    "socket",
    "urllib",
    "http",
    "requests",
    "httpx",
    "tweepy",
    "aiohttp",
    "subprocess",
}
FORBIDDEN_CALLS = {
    "unfollow",
    "follow",
    "mute",
    "block",
    "post",
    "tweet",
    "message",
    "system",
    "popen",
    "create_friendship",
    "destroy_friendship",
    "send_dm",
}


def run_tool(tool, args):
    return subprocess.run(
        [sys.executable, str(tool), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def config_path(tmp_path, **overrides):
    payload = {
        "protected_list_ids": ["protected-list-id-1", "protected-list-id-2"],
        "dormant_list_id": "dormant-list-id",
        "never_suggest": ["sample_never_suggest"],
        "big_account_followers": 100000,
        "daily_cap": 20,
        "round_size": 5,
    }
    payload.update(overrides)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def row(
    user_id,
    handle,
    *,
    follows_me=1,
    i_follow=1,
    i_muted=0,
    i_blocked=0,
    followers=10,
    last_post_at="2020-01-01",
    description=None,
):
    return {
        "x_user_id": str(user_id),
        "handle": handle,
        "follows_me": follows_me,
        "i_follow": i_follow,
        "i_muted": i_muted,
        "i_blocked": i_blocked,
        "followers_count": followers,
        "last_post_at": last_post_at,
        "description": description,
    }


def base_config(**overrides):
    payload = {
        "protected_list_ids": ["protected-list-id-1"],
        "dormant_list_id": "dormant-list-id",
        "never_suggest": ["sample_never_suggest"],
        "big_account_followers": 100000,
        "daily_cap": 20,
        "round_size": 5,
    }
    payload.update(overrides)
    return payload


def handles(rounds):
    return [[item["handle"] for item in chunk] for chunk in rounds]


def test_silence_buckets_use_whole_utc_days():
    as_of = date(2026, 12, 16)

    def bucket(days):
        when = as_of - timedelta(days=days)
        return unfollow_candidates.silence_bucket(
            unfollow_candidates.days_since(when.isoformat(), as_of)
        )

    assert bucket(730) == "2y+"
    assert bucket(729) == "1-2y"
    assert bucket(365) == "1-2y"
    assert bucket(364) == "6-12m"
    assert bucket(182) == "6-12m"
    assert bucket(181) is None
    assert bucket(0) is None
    assert unfollow_candidates.silence_bucket(None) is None
    late = "2024-12-16T23:30:00Z"
    midnight = "2024-12-16T00:00:00Z"
    assert unfollow_candidates.days_since(late, as_of) == unfollow_candidates.days_since(
        midnight, as_of
    )
    with pytest.raises(ValueError):
        unfollow_candidates.days_since("yesterday", as_of)


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Synthetic Tesla fan.", True),
        ("synthetic tesla fan.", True),
        ("Notes on SpaceX launches.", True),
        ("Works near xAI.", True),
        ("Synthetic teslaowner note.", False),
        ("space x is two words", False),
        ("XAIs next product", False),
        ("x.ai is not the word", False),
        (None, False),
        ("", False),
    ],
)
def test_needs_look_is_a_word_match(description, expected):
    assert unfollow_candidates.needs_look(description) is expected


def test_equal_silence_orders_smaller_user_id_first():
    as_of = date(2026, 12, 16)
    report = unfollow_candidates.build_report(
        [
            row(10, "sample_ten"),
            row(9, "sample_nine"),
        ],
        set(),
        set(),
        base_config(daily_cap=20, round_size=5),
        as_of,
    )
    assert handles(report["rounds"]) == [["sample_nine", "sample_ten"]]


def test_groups_stay_separate_and_holds_do_not_take_a_slot():
    as_of = date(2026, 12, 16)
    rows = [
        row(1, "sample_old", last_post_at="2018-01-01"),
        row(2, "sample_held", last_post_at="2017-01-01", description="Synthetic Tesla fan."),
        row(3, "sample_year", last_post_at="2025-06-01"),
        row(4, "sample_open", follows_me=0, last_post_at="2026-12-01"),
        row(5, "sample_mutual", follows_me=1, last_post_at="2026-12-01"),
        row(6, "sample_unknown_open", follows_me=0, last_post_at=None),
        row(7, "sample_dormant_only", follows_me=1, last_post_at="2026-12-02"),
        row(8, "sample_not_followed", i_follow=0, last_post_at="2010-01-01"),
    ]
    report = unfollow_candidates.build_report(
        rows,
        set(),
        {"7"},
        base_config(daily_cap=2, round_size=5),
        as_of,
    )
    assert handles(report["rounds"]) == [["sample_old", "sample_year"]]
    assert [item["handle"] for item in report["held"]] == ["sample_held"]
    assert report["held"][0]["flags"] == ["needs_look"]
    assert report["held"][0]["bucket"] == "2y+"
    assert report["picked"] == 2

    wide = unfollow_candidates.build_report(
        rows,
        set(),
        {"7"},
        base_config(daily_cap=20, round_size=5),
        as_of,
    )
    assert handles(wide["rounds"]) == [
        ["sample_old", "sample_year"],
        ["sample_open", "sample_unknown_open"],
        ["sample_dormant_only"],
    ]
    assert wide["rounds"][2][0]["flags"] == ["dormant"]
    assert wide["rounds"][2][0]["bucket"] == "dormant"
    assert wide["rounds"][1][0]["bucket"] == "no_follow_back"
    assert wide["rounds"][1][0]["follows_back"] == "no"
    assert "sample_mutual" not in str(handles(wide["rounds"]))
    assert "sample_not_followed" not in str(handles(wide["rounds"]))


def test_hard_exclusions_are_never_shown():
    as_of = date(2026, 12, 16)
    rows = [
        row(1, "sample_ok", followers=99999),
        row(2, "sample_big", followers=100000),
        row(3, "sample_null_count", followers=None),
        row(4, "sample_protected"),
        row(5, "sample_muted", i_muted=1),
        row(6, "sample_blocked", i_blocked=1),
        row(7, "Sample_Never_Suggest"),
        row(8, "sample_dormant_big", followers=100000),
        row(9, "sample_both"),
        row(10, "sample_unknown_follow", follows_me=None, last_post_at="2026-12-01"),
        row(11, "sample_silent_open", follows_me=0, last_post_at="2019-01-01"),
    ]
    report = unfollow_candidates.build_report(
        rows,
        {"4", "9"},
        {"8", "9"},
        base_config(),
        as_of,
    )
    shown = [
        item["handle"]
        for chunk in report["rounds"]
        for item in chunk
    ] + [item["handle"] for item in report["held"]]
    assert shown == ["sample_silent_open", "sample_ok", "sample_null_count"]
    assert all(item["bucket"] == "2y+" for chunk in report["rounds"] for item in chunk)
    assert report["rounds"][0][0]["follows_back"] == "no"


def test_unknown_follower_count_is_held_not_picked():
    as_of = date(2026, 12, 16)
    report = unfollow_candidates.build_report(
        [
            row(1, "sample_unknown_followers", followers=None, last_post_at="2010-01-01"),
            row(2, "sample_zero", followers=0, last_post_at="2019-01-01"),
            row(3, "sample_known", followers=3, last_post_at="2020-01-01"),
        ],
        set(),
        set(),
        base_config(daily_cap=1, round_size=5),
        as_of,
    )
    assert handles(report["rounds"]) == [["sample_zero"]]
    assert report["picked"] == 1
    assert [item["handle"] for item in report["held"]] == ["sample_unknown_followers"]
    assert report["held"][0]["flags"] == ["unknown_followers"]
    assert report["held"][0]["followers"] == ""
    hidden = unfollow_candidates.build_report(
        [row(9, "sample_hidden", followers=None, last_post_at="2010-01-01")],
        {"9"},
        set(),
        base_config(),
        as_of,
    )
    assert hidden["rounds"] == []
    assert hidden["held"] == []


def test_unimported_protected_or_dormant_list_exits(tmp_path):
    db = tmp_path / "lists.db"
    connect_accounts(db, [{"handle": "sample_9", "x_user_id": "9", "i_follow": 1}])
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO list_members (list_id, account_id) VALUES ('dormant-list-present', 1)"
    )
    conn.commit()
    conn.close()
    before = db.read_bytes()
    protected = config_path(
        tmp_path,
        protected_list_ids=["protected-list-missing"],
        dormant_list_id="dormant-list-present",
    )
    completed = run_tool(
        ROUNDS,
        ["--db", str(db), "--config", str(protected), "--as-of", AS_OF],
    )
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == (
        "protected list protected-list-missing has no members in the store; "
        f"import it with: python tools/ingest_followers.py --db {db} --file FILE "
        "--list protected --list-id protected-list-missing"
    )
    assert db.read_bytes() == before

    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO list_members (list_id, account_id) VALUES ('protected-list-present', 1)"
    )
    conn.commit()
    conn.close()
    dormant = config_path(
        tmp_path,
        protected_list_ids=["protected-list-present"],
        dormant_list_id="dormant-list-missing",
    )
    completed = run_tool(
        ROUNDS,
        ["--db", str(db), "--config", str(dormant), "--as-of", AS_OF],
    )
    assert completed.returncode == 1
    assert completed.stdout == ""
    assert completed.stderr.strip() == (
        "dormant list dormant-list-missing has no members in the store; "
        f"import it with: python tools/ingest_followers.py --db {db} --file FILE "
        "--list dormant --list-id dormant-list-missing"
    )


def test_keep_mark_is_shown_and_not_picked(monkeypatch):
    def extra(account):
        if account["handle"] == "sample_keep":
            return ["keep:founder"]
        return []

    monkeypatch.setattr(unfollow_candidates, "extra_hold_flags", extra)
    report = unfollow_candidates.build_report(
        [
            row(1, "sample_keep", description="Synthetic account used in tests."),
            row(2, "sample_plain"),
        ],
        set(),
        set(),
        base_config(round_size=5, daily_cap=20),
        date(2026, 12, 16),
    )
    assert handles(report["rounds"]) == [["sample_plain"]]
    assert report["held"][0]["handle"] == "sample_keep"
    assert report["held"][0]["flags"] == ["keep:founder"]
    assert unfollow_candidates.is_held(["keep:founder"]) is True
    assert unfollow_candidates.is_held(["dormant"]) is False


def test_render_lists_rounds_then_holds():
    report = unfollow_candidates.build_report(
        [
            row(2, "sample_b", last_post_at="2020-02-02", followers=4),
            row(1, "sample_a", last_post_at="2019-01-01", followers=3),
            row(
                3,
                "sample_look",
                last_post_at="2018-01-01",
                followers=8,
                description="Synthetic SpaceX note.",
            ),
        ],
        set(),
        set(),
        base_config(daily_cap=20, round_size=2),
        date(2026, 12, 16),
    )
    text = unfollow_candidates.render(report, date(2026, 12, 16), base_config(round_size=2))
    assert text.startswith("# Unfollow candidates\n")
    assert "as_of: 2026-12-16\n" in text
    assert "cap: 20\n" in text
    assert "round_size: 2\n" in text
    assert "picked: 2\n" in text
    assert "| handle | profile | bucket | last_post | followers | follows_back | flags |" in text
    assert "https://x.com/sample_a" in text
    assert text.index("## Round 1") < text.index("sample_a") < text.index("sample_b")
    assert text.index("## Needs your look") > text.index("## Round 1")
    assert text.index("sample_look") > text.index("## Needs your look")
    assert "protected-list-id" not in text
    assert "x_user_id" not in text


def test_ranking_source_reads_cap_from_config():
    tree = ast.parse(ROUNDS.read_text(encoding="utf-8"))
    numbers = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, int)
    ]
    assert 20 not in numbers
    assert 5 not in numbers
    assert 100000 not in numbers
    assert 730 in numbers and 365 in numbers and 182 in numbers


def test_rounds_module_has_no_write_or_action_calls():
    source = ROUNDS.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    assert imports.isdisjoint(FORBIDDEN_IMPORTS)
    calls = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                calls.add(func.id)
            elif isinstance(func, ast.Attribute):
                calls.add(func.attr)
    assert calls.isdisjoint(FORBIDDEN_CALLS)
    assert "mode=ro" in source
    assert "query_only" in source
    folded = source.casefold()
    for word in ("insert", "update", "delete", "replace"):
        assert word not in folded


def test_loader_module_has_no_network_calls():
    source = LOADER.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module.split(".")[0])
    assert imports.isdisjoint(FORBIDDEN_IMPORTS)


def test_example_config_is_placeholders_and_private_file_is_ignored():
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    loaded = unfollow_candidates.load_config(EXAMPLE)
    assert loaded["big_account_followers"] == 100000
    assert loaded["daily_cap"] == 20
    assert loaded["round_size"] == 5
    assert example["protected_list_ids"] == ["protected-list-id-1", "protected-list-id-2"]
    assert example["dormant_list_id"] == "dormant-list-id"
    assert example["never_suggest"] == ["sample_never_suggest"]
    assert "config.json" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


def test_config_rejects_a_bool_threshold(tmp_path):
    path = config_path(tmp_path, big_account_followers=True)
    with pytest.raises(ValueError, match="big_account_followers"):
        unfollow_candidates.load_config(path)


def build_synthetic_store(db):
    loads = [
        (FIXTURES / "unfollow_following.json", "following", None),
        (FIXTURES / "unfollow_followers.json", "followers", None),
        (FIXTURES / "unfollow_muted.json", "muted", None),
        (FIXTURES / "unfollow_blocked.json", "blocked", None),
        (FIXTURES / "unfollow_protected.json", "protected", "protected-list-id-1"),
        (FIXTURES / "unfollow_protected.json", "protected", "protected-list-id-2"),
        (FIXTURES / "unfollow_dormant.json", "dormant", "dormant-list-id"),
    ]
    for path, kind, list_id in loads:
        command = [
            sys.executable,
            str(INGEST),
            "--db",
            str(db),
            "--file",
            str(path),
            "--list",
            kind,
            "--date",
            "2026-12-01",
        ]
        if list_id:
            command.extend(["--list-id", list_id])
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
        assert completed.returncode == 0, completed.stderr
    loaded = run_tool(
        LOADER,
        [
            "--db",
            str(db),
            "--file",
            str(FIXTURES / "unfollow_last_posts.csv"),
            "--date",
            AS_OF,
            "--limit",
            "50",
            "--fresh-days",
            "7",
        ],
    )
    assert loaded.returncode == 0, loaded.stderr
    summary = json.loads(loaded.stdout)
    assert summary["checked"] == 18
    assert summary["remaining"] == 0


def parse_sections(text):
    sections = []
    title = None
    rows = []
    for line in text.splitlines():
        if line.startswith("## "):
            if title is not None:
                sections.append((title, rows))
            title = line[3:]
            rows = []
            continue
        if not line.startswith("| ") or line.startswith("| handle") or line.startswith("| ---"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        rows.append(
            {
                "handle": cells[0],
                "profile": cells[1],
                "bucket": cells[2],
                "last_post": cells[3],
                "followers": cells[4],
                "follows_back": cells[5],
                "flags": cells[6],
            }
        )
    if title is not None:
        sections.append((title, rows))
    return sections


def test_cli_on_synthetic_store_ranks_rounds_and_does_not_write(tmp_path):
    db = tmp_path / "synthetic.db"
    build_synthetic_store(db)
    before = db.read_bytes()
    completed = run_tool(
        ROUNDS,
        ["--db", str(db), "--config", str(EXAMPLE), "--as-of", AS_OF],
    )
    assert completed.returncode == 0, completed.stderr
    assert db.read_bytes() == before
    text = completed.stdout
    assert text.startswith("# Unfollow candidates\n")
    assert "as_of: 2026-12-16\n" in text
    assert "cap: 20\n" in text
    assert "round_size: 5\n" in text
    assert "picked: 11\n" in text
    for hidden in (
        "sample_protected",
        "sample_big",
        "sample_muted",
        "sample_blocked",
        "sample_never_suggest",
        "sample_recent_mutual",
        "sample_fan",
        "protected-list-id",
        "dormant-list-id",
    ):
        assert hidden not in text
    sections = parse_sections(text)
    rounds = [rows for title, rows in sections if title.startswith("Round ")]
    held = [rows for title, rows in sections if title == "Needs your look"]
    assert [row["handle"] for row in rounds[0]] == [
        "sample_dormant_old",
        "sample_silent_2018",
        "sample_teslaowner",
        "sample_silent_2020",
        "sample_silent_2021",
    ]
    assert [row["handle"] for row in rounds[1]] == [
        "sample_almost_big",
        "sample_year_2025",
        "sample_half_2026",
    ]
    assert [row["bucket"] for row in rounds[1]] == ["2y+", "1-2y", "6-12m"]
    assert [row["handle"] for row in rounds[2]] == [
        "sample_recent_open",
        "sample_unknown_open",
    ]
    assert rounds[2][0]["bucket"] == "no_follow_back"
    assert rounds[2][0]["follows_back"] == "no"
    assert rounds[2][1]["last_post"] == ""
    assert [row["handle"] for row in rounds[3]] == ["sample_dormant_new"]
    assert rounds[3][0]["flags"] == "dormant"
    assert rounds[0][0]["flags"] == "dormant"
    assert rounds[0][0]["profile"] == "https://x.com/sample_dormant_old"
    assert rounds[0][0]["followers"] == "14"
    assert rounds[0][0]["last_post"] == "2017-04-04"
    assert rounds[0][2]["flags"] == ""
    assert [row["handle"] for row in held[0]] == ["sample_needs_tesla"]
    assert held[0][0]["flags"] == "needs_look"
    assert held[0][0]["bucket"] == "2y+"
    families = []
    for chunk in rounds:
        kinds = set()
        for item in chunk:
            if item["bucket"] in {"2y+", "1-2y", "6-12m"}:
                kinds.add("silence")
            else:
                kinds.add(item["bucket"])
        assert len(kinds) == 1
        families.append(kinds.pop())
    assert families == ["silence", "silence", "no_follow_back", "dormant"]
    lint = run_tool(LINT, ["--db", str(db)])
    assert lint.returncode == 0, lint.stdout


def test_fixture_handles_are_synthetic():
    for path in FIXTURES.glob("unfollow_*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        for item in payload["data"]:
            assert item["username"].startswith("sample_")
            assert "@" not in item["username"]
            description = item.get("description") or ""
            assert "@" not in description


def connect_accounts(db, rows):
    conn = sqlite3.connect(db)
    conn.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    for item in rows:
        conn.execute(
            """
            INSERT INTO accounts (
                handle, x_user_id, follows_me, i_follow, verified,
                followers_count, first_seen, last_seen
            ) VALUES (?, ?, 0, ?, 0, 1, '2026-01-01', '2026-01-01')
            """,
            (item["handle"], item["x_user_id"], item["i_follow"]),
        )
    conn.commit()
    conn.close()


def test_loader_is_paced_resumable_and_skips_fresh_rows(tmp_path):
    db = tmp_path / "paced.db"
    connect_accounts(
        db,
        [
            {"handle": "sample_8", "x_user_id": "8", "i_follow": 0},
            {"handle": "sample_9", "x_user_id": "9", "i_follow": 1},
            {"handle": "sample_10", "x_user_id": "10", "i_follow": 1},
            {"handle": "sample_11", "x_user_id": "11", "i_follow": 1},
        ],
    )
    source = tmp_path / "last_posts.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["x_user_id", "last_post_at"])
        writer.writeheader()
        writer.writerow({"x_user_id": "8", "last_post_at": "2010-01-01"})
        writer.writerow({"x_user_id": "9", "last_post_at": "2020-01-01"})
        writer.writerow({"x_user_id": "10", "last_post_at": "2021-01-01"})
        writer.writerow({"x_user_id": "11", "last_post_at": "2022-01-01"})
    original = source.read_bytes()

    def load(day):
        completed = run_tool(
            LOADER,
            [
                "--db",
                str(db),
                "--file",
                str(source),
                "--date",
                day,
                "--limit",
                "2",
                "--fresh-days",
                "7",
            ],
        )
        assert completed.returncode == 0, completed.stderr
        return json.loads(completed.stdout)

    first = load("2026-12-16")
    assert first["checked"] == 2
    assert first["remaining"] == 1
    assert first["skipped_fresh"] == 0
    conn = sqlite3.connect(db)
    stored = {
        user_id: (last_post, checked, follow)
        for user_id, last_post, checked, follow in conn.execute(
            "SELECT x_user_id, last_post_at, last_post_checked_at, i_follow FROM accounts"
        )
    }
    conn.close()
    assert stored["9"] == ("2020-01-01", "2026-12-16", 1)
    assert stored["10"] == ("2021-01-01", "2026-12-16", 1)
    assert stored["11"] == (None, None, 1)
    assert stored["8"] == (None, None, 0)

    second = load("2026-12-16")
    assert second["checked"] == 1
    assert second["skipped_fresh"] == 2
    assert second["remaining"] == 0
    third = load("2026-12-16")
    assert third["checked"] == 0
    assert third["skipped_fresh"] == 3

    later = load("2026-12-23")
    assert later["checked"] == 2
    conn = sqlite3.connect(db)
    checked = dict(
        conn.execute(
            "SELECT x_user_id, last_post_checked_at FROM accounts WHERE i_follow = 1"
        ).fetchall()
    )
    conn.close()
    assert checked == {
        "9": "2026-12-23",
        "10": "2026-12-23",
        "11": "2026-12-16",
    }
    assert source.read_bytes() == original


def test_loader_prefers_the_file_and_falls_back_to_posts(tmp_path):
    db = tmp_path / "posts.db"
    connect_accounts(
        db,
        [
            {"handle": "sample_file", "x_user_id": "21", "i_follow": 1},
            {"handle": "sample_posts", "x_user_id": "22", "i_follow": 1},
        ],
    )
    conn = sqlite3.connect(db)
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost, reference_type)
        VALUES ('9001', 1, 'Synthetic post.', '2026-01-02T03:04:05Z', 0, 'none')
        """
    )
    conn.execute(
        """
        INSERT INTO posts (x_post_id, account_id, text, created_at, is_repost, reference_type)
        VALUES ('9002', 2, 'Synthetic post.', '2024-05-06T00:00:00Z', 0, 'none')
        """
    )
    conn.commit()
    conn.close()
    source = tmp_path / "last_posts.json"
    source.write_text(
        json.dumps(
            {
                "data": [
                    {
                        "id": "21",
                        "username": "sample_file",
                        "last_post_at": "2020-01-01T00:00:00Z",
                        "description": "Synthetic SpaceX note.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    completed = run_tool(
        LOADER,
        ["--db", str(db), "--file", str(source), "--date", AS_OF, "--limit", "10"],
    )
    assert completed.returncode == 0, completed.stderr
    conn = sqlite3.connect(db)
    rows = conn.execute(
        """
        SELECT x_user_id, last_post_at, description
        FROM accounts ORDER BY x_user_id
        """
    ).fetchall()
    conn.close()
    assert rows == [
        ("21", "2020-01-01T00:00:00Z", "Synthetic SpaceX note."),
        ("22", "2024-05-06T00:00:00Z", None),
    ]


def test_bad_last_post_file_does_not_write(tmp_path):
    db = tmp_path / "bad.db"
    connect_accounts(db, [{"handle": "sample_9", "x_user_id": "9", "i_follow": 1}])
    source = tmp_path / "bad.csv"
    source.write_text("x_user_id,last_post_at\n9,yesterday\n", encoding="utf-8")
    original_db = db.read_bytes()
    original_file = source.read_bytes()
    completed = run_tool(
        LOADER,
        ["--db", str(db), "--file", str(source), "--date", AS_OF, "--limit", "5"],
    )
    assert completed.returncode == 1
    assert "last_post_at" in completed.stderr
    assert db.read_bytes() == original_db
    assert source.read_bytes() == original_file


def test_rounds_refuse_a_bad_stored_timestamp(tmp_path):
    db = tmp_path / "bad-date.db"
    connect_accounts(
        db,
        [
            {"handle": "sample_9", "x_user_id": "9", "i_follow": 1},
            {"handle": "sample_member", "x_user_id": "10", "i_follow": 0},
        ],
    )
    conn = sqlite3.connect(db)
    conn.execute("UPDATE accounts SET last_post_at = 'yesterday' WHERE x_user_id = '9'")
    for list_id in ("protected-list-id-1", "protected-list-id-2", "dormant-list-id"):
        conn.execute(
            "INSERT INTO list_members (list_id, account_id) VALUES (?, 2)",
            (list_id,),
        )
    conn.commit()
    conn.close()
    before = db.read_bytes()
    completed = run_tool(
        ROUNDS,
        ["--db", str(db), "--config", str(EXAMPLE), "--as-of", AS_OF],
    )
    assert completed.returncode == 1
    assert "yesterday" in completed.stderr
    assert completed.stdout == ""
    assert db.read_bytes() == before


def test_following_ingest_stores_description(tmp_path):
    db = tmp_path / "bios.db"
    run_ingest(db, DAY1, "following", "2026-01-01")
    conn = sqlite3.connect(db)
    bio = conn.execute(
        "SELECT description FROM accounts WHERE x_user_id = '1001'"
    ).fetchone()[0]
    conn.close()
    assert bio == "Synthetic account used in tests."

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "propose_config.py"
INGEST = ROOT / "tools" / "ingest_followers.py"
ROUNDS = ROOT / "tools" / "unfollow_candidates.py"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
FOLLOWING = FIXTURES / "propose_following.json"
FOLLOWING_PAGE = FIXTURES / "propose_following_page.json"
FOLLOWING_LINKS = FIXTURES / "propose_following_links.json"
LISTS = FIXTURES / "propose_lists.json"
LISTS_PAGE = FIXTURES / "propose_lists_page.json"
PROTECTED_MEMBERS = FIXTURES / "propose_protected_members.json"
DORMANT_MEMBERS = FIXTURES / "propose_dormant_members.json"
SAVED_CONFIG = FIXTURES / "propose_saved_config.json"


def run_tool(args):
    return subprocess.run(
        [sys.executable, str(TOOL), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def run_python(tool, args):
    return subprocess.run(
        [sys.executable, str(tool), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def propose_args(tmp_path, following=FOLLOWING, lists=LISTS, state=None, goal=None):
    draft = tmp_path / "config.draft.json"
    args = [
        "propose",
        "--following",
        str(following),
        "--lists",
        str(lists),
        "--out-draft",
        str(draft),
    ]
    if state is not None:
        args.extend(["--state", str(state)])
    if goal is not None:
        args.extend(["--goal", goal])
    return args, draft


def test_propose_is_deterministic_and_idempotent(tmp_path):
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    first_dir.mkdir()
    second_dir.mkdir()
    first_args, first_draft = propose_args(first_dir, goal="both_cautious")
    second_args, second_draft = propose_args(second_dir, goal="both_cautious")

    first = run_tool(first_args)
    second = run_tool(second_args)
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert first_draft.read_bytes() == second_draft.read_bytes()

    again = run_tool(first_args)
    assert again.returncode == 0, again.stderr
    assert first_draft.read_bytes() == second_draft.read_bytes()

    draft = json.loads(first_draft.read_text(encoding="utf-8"))
    summary = json.loads(first.stdout)
    assert draft["protected_list_ids"] == ["list-family-1", "list-friends-1"]
    assert draft["dormant_list_id"] == "list-dormant-1"
    assert draft["never_suggest"] == []
    assert draft["big_account_followers"] == 100000
    assert draft["daily_cap"] == 10
    assert draft["round_size"] == 5
    assert "samplecorp" in draft["needs_look_keywords"]
    assert draft["needs_look_patterns"] == []
    assert isinstance(draft["needs_look_pairs"], list)
    assert "rationale" in summary
    for key in (
        "protected_list_ids",
        "dormant_list_id",
        "big_account_followers",
        "daily_cap",
        "needs_look_keywords",
        "never_suggest",
    ):
        assert key in summary["rationale"]
        assert isinstance(summary["rationale"][key], str)
        assert summary["rationale"][key] != ""


def test_propose_refuses_partial_pages_without_touching_files(tmp_path):
    draft = tmp_path / "config.draft.json"
    state = tmp_path / "onboarding_state.json"
    draft.write_text('{"keep": true}\n', encoding="utf-8")
    state.write_text('{"keep": true}\n', encoding="utf-8")
    before_draft = draft.read_bytes()
    before_state = state.read_bytes()

    following_page = run_tool(
        [
            "propose",
            "--following",
            str(FOLLOWING_PAGE),
            "--lists",
            str(LISTS),
            "--out-draft",
            str(draft),
            "--state",
            str(state),
        ]
    )
    assert following_page.returncode == 1
    assert "next_token" in following_page.stderr
    assert draft.read_bytes() == before_draft
    assert state.read_bytes() == before_state

    lists_page = run_tool(
        [
            "propose",
            "--following",
            str(FOLLOWING),
            "--lists",
            str(LISTS_PAGE),
            "--out-draft",
            str(draft),
            "--state",
            str(state),
        ]
    )
    assert lists_page.returncode == 1
    assert "next_token" in lists_page.stderr
    assert draft.read_bytes() == before_draft
    assert state.read_bytes() == before_state


def test_propose_resumes_from_saved_onboarding_state(tmp_path):
    state = tmp_path / "onboarding_state.json"
    draft = tmp_path / "config.draft.json"
    state.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "stages": [
                    "preflight",
                    "goal_capture",
                    "audit_lists",
                    "review_config",
                    "dry_run",
                    "activate",
                    "completed",
                ],
                "completed_stages": ["preflight", "goal_capture"],
                "current_stage": "audit_lists",
                "goal": "cleanup",
                "draft_config_path": str(draft),
                "last_error": "following list is incomplete; load all pages",
                "updated_at": "2026-12-20T00:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    before = run_tool(["status", "--state", str(state)])
    assert before.returncode == 0, before.stderr
    before_status = json.loads(before.stdout)
    assert before_status["incomplete"] is True
    assert before_status["next_stage"] == "audit_lists"
    assert "resume" in before_status["resume_prompt"].casefold()

    args, written = propose_args(tmp_path, state=state, goal="cleanup")
    proposed = run_tool(args)
    assert proposed.returncode == 0, proposed.stderr
    assert written == draft
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert saved["schema_version"] == 1
    assert saved["goal"] == "cleanup"
    assert saved["last_error"] is None
    assert "audit_lists" in saved["completed_stages"]
    assert saved["current_stage"] == "review_config"
    assert saved["draft_config_path"] == str(draft)

    after = run_tool(["status", "--state", str(state)])
    assert after.returncode == 0, after.stderr
    after_status = json.loads(after.stdout)
    assert after_status["incomplete"] is True
    assert after_status["next_stage"] == "review_config"
    assert "preflight" in after_status["completed_stages"]
    assert "goal_capture" in after_status["completed_stages"]
    assert "audit_lists" in after_status["completed_stages"]


def test_commit_rejects_invalid_draft_without_overwriting_config(tmp_path):
    config = tmp_path / "config.json"
    original = {
        "protected_list_ids": ["list-keep-1"],
        "dormant_list_id": "list-dormant-keep",
        "never_suggest": ["sample_user_9"],
        "big_account_followers": 100000,
        "daily_cap": 10,
        "round_size": 5,
        "needs_look_keywords": [],
        "needs_look_patterns": [],
        "needs_look_pairs": [],
    }
    config.write_text(json.dumps(original) + "\n", encoding="utf-8")
    before = config.read_bytes()
    draft = tmp_path / "config.draft.json"
    draft.write_text(
        json.dumps(
            {
                "protected_list_ids": ["list-friends-1"],
                "dormant_list_id": "list-dormant-1",
                "never_suggest": [],
                "big_account_followers": 100000,
                "daily_cap": 0,
                "round_size": 5,
                "needs_look_keywords": [],
                "needs_look_patterns": [],
                "needs_look_pairs": [{"keywords": ["samplecorp"]}],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    rejected = run_tool(
        ["commit", "--draft", str(draft), "--out", str(config)]
    )
    assert rejected.returncode == 1
    assert config.read_bytes() == before


def test_commit_writes_config_and_unfollow_candidates_accepts_it(tmp_path):
    state = tmp_path / "onboarding_state.json"
    args, draft = propose_args(tmp_path, state=state, goal="both_cautious")
    proposed = run_tool(args)
    assert proposed.returncode == 0, proposed.stderr

    config = tmp_path / "config.json"
    committed = run_tool(
        [
            "commit",
            "--draft",
            str(draft),
            "--out",
            str(config),
            "--state",
            str(state),
        ]
    )
    assert committed.returncode == 0, committed.stderr
    payload = json.loads(config.read_text(encoding="utf-8"))
    draft_payload = json.loads(draft.read_text(encoding="utf-8"))
    assert payload == draft_payload

    saved = json.loads(state.read_text(encoding="utf-8"))
    assert "review_config" in saved["completed_stages"]
    assert saved["current_stage"] == "dry_run"

    db = tmp_path / "xtend.db"
    following = run_python(
        INGEST,
        [
            "--db",
            str(db),
            "--file",
            str(FOLLOWING),
            "--list",
            "following",
            "--date",
            "2026-12-16",
        ],
    )
    assert following.returncode == 0, following.stderr
    for list_id in payload["protected_list_ids"]:
        imported = run_python(
            INGEST,
            [
                "--db",
                str(db),
                "--file",
                str(PROTECTED_MEMBERS),
                "--list",
                "protected",
                "--list-id",
                list_id,
                "--date",
                "2026-12-16",
            ],
        )
        assert imported.returncode == 0, imported.stderr
    dormant = run_python(
        INGEST,
        [
            "--db",
            str(db),
            "--file",
            str(DORMANT_MEMBERS),
            "--list",
            "dormant",
            "--list-id",
            payload["dormant_list_id"],
            "--date",
            "2026-12-16",
        ],
    )
    assert dormant.returncode == 0, dormant.stderr

    rounds = run_python(
        ROUNDS,
        ["--db", str(db), "--config", str(config), "--as-of", "2026-12-16"],
    )
    assert rounds.returncode == 0, rounds.stderr
    assert "daily_cap" not in rounds.stderr


def test_propose_keeps_saved_config_choices(tmp_path, monkeypatch):
    saved = json.loads(SAVED_CONFIG.read_text(encoding="utf-8"))
    (tmp_path / "config.json").write_text(
        json.dumps(saved) + "\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    args, draft_path = propose_args(tmp_path)
    proposed = run_tool(args)
    assert proposed.returncode == 0, proposed.stderr
    draft = json.loads(draft_path.read_text(encoding="utf-8"))
    assert draft["protected_list_ids"] == saved["protected_list_ids"]
    assert draft["dormant_list_id"] == saved["dormant_list_id"]
    assert draft["never_suggest"] == saved["never_suggest"]
    assert draft["big_account_followers"] == saved["big_account_followers"]
    assert draft["daily_cap"] == saved["daily_cap"]
    assert draft["round_size"] == saved["round_size"]
    assert draft["needs_look_keywords"] == saved["needs_look_keywords"]
    assert draft["needs_look_patterns"] == saved["needs_look_patterns"]
    assert draft["needs_look_pairs"] == saved["needs_look_pairs"]


def test_propose_keywords_skip_links_and_keep_short_words(tmp_path):
    args, draft_path = propose_args(tmp_path, following=FOLLOWING_LINKS)
    proposed = run_tool(args)
    assert proposed.returncode == 0, proposed.stderr
    draft = json.loads(draft_path.read_text(encoding="utf-8"))
    keywords = draft["needs_look_keywords"]
    assert "https" not in keywords
    assert "http" not in keywords
    assert "www" not in keywords
    assert "links" not in keywords
    assert "example" not in keywords
    assert "sample_handle_1" not in keywords
    assert "lab" in keywords
    assert "notes" in keywords


def test_propose_prints_plain_words_summary(tmp_path):
    args, _draft = propose_args(tmp_path)
    proposed = run_tool(args)
    assert proposed.returncode == 0, proposed.stderr
    summary = json.loads(proposed.stdout)
    plain = summary["plain_summary"]
    assert isinstance(plain, str)
    lines = [line for line in plain.splitlines() if line.strip()]
    assert 2 <= len(lines) <= 8
    folded = plain.casefold()
    for banned in (
        ".json",
        "needs_look",
        "protected_list",
        "dormant_list",
        "never_suggest",
        "big_account",
        "rationale",
        "daily_cap",
        "round_size",
    ):
        assert banned not in folded
    assert "keep" in folded or "list" in folded
    assert "day" in folded or "daily" in folded


def test_propose_source_has_no_hardcoded_user_niche():
    source = TOOL.read_text(encoding="utf-8").casefold()
    for word in ("tesla", "spacex", "xai", "grok"):
        assert word not in source
    fixtures = " ".join(
        path.read_text(encoding="utf-8").casefold()
        for path in FIXTURES.glob("propose_*.json")
    )
    assert "sample_user_1" in fixtures
    for word in ("tesla", "spacex", "xai"):
        assert word not in fixtures

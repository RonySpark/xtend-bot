import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "stranger_audit.py"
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

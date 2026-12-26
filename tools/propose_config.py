#!/usr/bin/env python3
"""Propose a local config from saved following and list files. Nothing on X is changed."""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
STAGES = (
    "preflight",
    "goal_capture",
    "audit_lists",
    "review_config",
    "dry_run",
    "activate",
    "completed",
)
GOALS = ("cleanup", "grow_mutuals", "both_cautious")
DEFAULT_GOAL = "both_cautious"
DEFAULT_BIG_ACCOUNT_FOLLOWERS = 100000
DEFAULT_DAILY_CAP = 10
DEFAULT_ROUND_SIZE = 5
MAX_LOOK_KEYWORDS = 8
MIN_KEYWORD_DOCS = 2
TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]{3,}")
PROTECTED_NAME_MARKERS = (
    "friend",
    "family",
    "vip",
    "neighbour",
    "neighbor",
    "keep",
    "core",
    "team",
)
DORMANT_NAME_MARKERS = ("dormant", "inactive", "quiet")
ROLE_WORDS = frozenset(
    {
        "advisor",
        "analyst",
        "architect",
        "builder",
        "consultant",
        "designer",
        "developer",
        "director",
        "engineer",
        "founder",
        "journalist",
        "manager",
        "researcher",
        "scientist",
        "writer",
    }
)
STOPWORDS = frozenset(
    {
        "about",
        "after",
        "again",
        "also",
        "been",
        "being",
        "both",
        "could",
        "does",
        "doing",
        "from",
        "have",
        "here",
        "into",
        "just",
        "like",
        "more",
        "most",
        "only",
        "other",
        "over",
        "same",
        "some",
        "such",
        "than",
        "that",
        "them",
        "then",
        "they",
        "this",
        "those",
        "through",
        "very",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "will",
        "with",
        "would",
        "your",
    }
)
def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def read_json(path):
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"file not found: {file_path}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {file_path}: {exc}") from exc


def refuse_partial_page(payload, label):
    if not isinstance(payload, dict):
        raise ValueError(f"{label} JSON root must be an object")
    meta = payload.get("meta")
    if isinstance(meta, dict) and meta.get("next_token"):
        raise ValueError(
            f"{label} list is incomplete; meta.next_token is set. Load all pages."
        )


def atomic_write_json(path, payload):
    file_path = Path(path)
    tmp_path = file_path.with_name(file_path.name + ".tmp")
    data = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, file_path)


def as_string_list(value, label, allow_empty_items=False):
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list of strings")
    cleaned = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{label} must be a list of strings")
        if item == "" and not allow_empty_items:
            raise ValueError(f"{label} must be a list of strings")
        cleaned.append(item)
    return cleaned


def as_positive_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be an integer greater than 0")
    return value


def parse_pairs(value):
    if not isinstance(value, list):
        raise ValueError("needs_look_pairs must be a list")
    pairs = []
    for index, pair in enumerate(value):
        if not isinstance(pair, dict):
            raise ValueError(f"needs_look_pairs[{index}] must be an object")
        keywords = pair.get("keywords")
        roles = pair.get("roles")
        if (
            not isinstance(keywords, list)
            or not keywords
            or not all(isinstance(item, str) and item != "" for item in keywords)
        ):
            raise ValueError(
                f"needs_look_pairs[{index}].keywords must be a list of strings"
            )
        if (
            not isinstance(roles, list)
            or not roles
            or not all(isinstance(item, str) and item != "" for item in roles)
        ):
            raise ValueError(
                f"needs_look_pairs[{index}].roles must be a list of strings"
            )
        pairs.append({"keywords": list(keywords), "roles": list(roles)})
    return pairs


def validate_config(payload):
    if not isinstance(payload, dict):
        raise ValueError("config root must be an object")
    required = (
        "protected_list_ids",
        "dormant_list_id",
        "never_suggest",
        "big_account_followers",
        "daily_cap",
        "round_size",
    )
    for key in required:
        if key not in payload:
            raise ValueError(f"config missing {key}")
    dormant = payload["dormant_list_id"]
    if not isinstance(dormant, str) or dormant == "":
        raise ValueError("dormant_list_id must be a non-empty string")
    return {
        "protected_list_ids": as_string_list(
            payload["protected_list_ids"], "protected_list_ids"
        ),
        "dormant_list_id": dormant,
        "never_suggest": as_string_list(payload["never_suggest"], "never_suggest"),
        "big_account_followers": as_positive_int(
            payload["big_account_followers"], "big_account_followers"
        ),
        "daily_cap": as_positive_int(payload["daily_cap"], "daily_cap"),
        "round_size": as_positive_int(payload["round_size"], "round_size"),
        "needs_look_keywords": as_string_list(
            payload.get("needs_look_keywords", []), "needs_look_keywords"
        ),
        "needs_look_patterns": as_string_list(
            payload.get("needs_look_patterns", []), "needs_look_patterns"
        ),
        "needs_look_pairs": parse_pairs(payload.get("needs_look_pairs", [])),
    }


def following_users(payload):
    refuse_partial_page(payload, "following")
    data = payload.get("data")
    if data is None:
        meta = payload.get("meta")
        if isinstance(meta, dict) and meta.get("result_count") == 0:
            return []
        raise ValueError("following JSON has no data array")
    if not isinstance(data, list):
        raise ValueError("following data must be an array")
    users = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ValueError(f"following data[{index}] is not an object")
        description = item.get("description")
        if description is None:
            description = ""
        elif not isinstance(description, str):
            raise ValueError(f"following data[{index}].description must be a string")
        metrics = item.get("public_metrics") or {}
        if not isinstance(metrics, dict):
            raise ValueError(f"following data[{index}].public_metrics must be an object")
        followers = metrics.get("followers_count")
        if followers is not None and (
            isinstance(followers, bool) or not isinstance(followers, int)
        ):
            raise ValueError(
                f"following data[{index}].followers_count must be an integer"
            )
        users.append({"description": description, "followers_count": followers})
    return users


def list_rows(payload):
    refuse_partial_page(payload, "lists")
    rows = []
    if isinstance(payload.get("data"), list):
        rows.extend(payload["data"])
    for key in ("owned", "followed", "lists"):
        value = payload.get(key)
        if isinstance(value, list):
            rows.extend(value)
        elif isinstance(value, dict) and isinstance(value.get("data"), list):
            rows.extend(value["data"])
            refuse_partial_page(value, f"lists.{key}")
    if not rows and payload.get("data") is None and not any(
        key in payload for key in ("owned", "followed", "lists")
    ):
        meta = payload.get("meta")
        if isinstance(meta, dict) and meta.get("result_count") == 0:
            return []
        raise ValueError("lists JSON has no data array")
    parsed = []
    seen = set()
    for index, item in enumerate(rows):
        if not isinstance(item, dict):
            raise ValueError(f"lists data[{index}] is not an object")
        list_id = item.get("id")
        name = item.get("name")
        if list_id is None or not isinstance(name, str) or name == "":
            raise ValueError(f"lists data[{index}] needs id and name")
        list_id = str(list_id)
        if list_id in seen:
            continue
        seen.add(list_id)
        description = item.get("description") or ""
        if not isinstance(description, str):
            raise ValueError(f"lists data[{index}].description must be a string")
        parsed.append({"id": list_id, "name": name, "description": description})
    return parsed


def name_matches(text, markers):
    folded = text.casefold()
    return any(marker in folded for marker in markers)


def classify_lists(rows):
    protected = []
    dormant = []
    protected_notes = []
    dormant_notes = []
    for row in rows:
        haystack = f"{row['name']} {row['description']}"
        if name_matches(haystack, DORMANT_NAME_MARKERS):
            dormant.append(row)
            dormant_notes.append(
                f"{row['id']} ({row['name']}) looks like a dormant or quiet list."
            )
            continue
        if name_matches(haystack, PROTECTED_NAME_MARKERS):
            protected.append(row)
            protected_notes.append(
                f"{row['id']} ({row['name']}) looks like a keep list "
                "(friends, family, vip, neighbours, keep, core, or team)."
            )
    protected_ids = sorted(row["id"] for row in protected)
    dormant_id = ""
    if dormant:
        dormant_sorted = sorted(dormant, key=lambda row: row["id"])
        dormant_id = dormant_sorted[0]["id"]
    return protected_ids, dormant_id, protected_notes, dormant_notes


def bio_tokens(description):
    tokens = []
    for raw in TOKEN_RE.findall(description or ""):
        token = raw.casefold()
        if token in STOPWORDS:
            continue
        tokens.append(token)
    return tokens


def propose_look_rules(users):
    doc_tokens = []
    for user in users:
        tokens = bio_tokens(user["description"])
        if tokens:
            doc_tokens.append(tokens)
    counts = {}
    role_hits = {}
    for tokens in doc_tokens:
        unique = set(tokens)
        roles = sorted(token for token in unique if token in ROLE_WORDS)
        domains = [token for token in unique if token not in ROLE_WORDS]
        for token in domains:
            counts[token] = counts.get(token, 0) + 1
            if roles:
                role_hits.setdefault(token, set()).update(roles)
    ranked = sorted(
        (
            (count, token)
            for token, count in counts.items()
            if count >= MIN_KEYWORD_DOCS
        ),
        key=lambda item: (-item[0], item[1]),
    )
    keywords = [token for _count, token in ranked[:MAX_LOOK_KEYWORDS]]
    pairs = []
    for token in keywords:
        roles = sorted(role_hits.get(token, ()))
        if roles:
            pairs.append({"keywords": [token], "roles": roles})
    return keywords, pairs


def default_state(goal, draft_path):
    return {
        "schema_version": SCHEMA_VERSION,
        "stages": list(STAGES),
        "completed_stages": [],
        "current_stage": "preflight",
        "goal": goal,
        "draft_config_path": draft_path,
        "last_error": None,
        "updated_at": utc_now(),
    }


def load_state(path, goal, draft_path):
    file_path = Path(path)
    if not file_path.exists():
        return default_state(goal, draft_path)
    payload = read_json(file_path)
    if not isinstance(payload, dict):
        raise ValueError("onboarding state root must be an object")
    state = default_state(goal, draft_path)
    if payload.get("schema_version") not in (None, SCHEMA_VERSION):
        raise ValueError("onboarding state schema_version must be 1")
    completed = payload.get("completed_stages") or []
    if not isinstance(completed, list) or not all(
        isinstance(item, str) for item in completed
    ):
        raise ValueError("completed_stages must be a list of strings")
    state["completed_stages"] = [stage for stage in STAGES if stage in completed]
    current = payload.get("current_stage") or "preflight"
    if current not in STAGES:
        raise ValueError(f"unknown current_stage: {current}")
    state["current_stage"] = current
    if payload.get("goal") in GOALS:
        state["goal"] = payload["goal"]
    if isinstance(payload.get("draft_config_path"), str):
        state["draft_config_path"] = payload["draft_config_path"]
    state["last_error"] = payload.get("last_error")
    return state


def mark_stage(state, finished, next_stage):
    completed = list(state.get("completed_stages") or [])
    if finished not in completed:
        completed.append(finished)
    state["completed_stages"] = [stage for stage in STAGES if stage in completed]
    state["current_stage"] = next_stage
    state["last_error"] = None
    state["updated_at"] = utc_now()
    return state


def next_stage_after(completed):
    done = set(completed)
    for stage in STAGES:
        if stage not in done:
            return stage
    return "completed"


def resume_prompt(state):
    current = state.get("current_stage") or "preflight"
    if current == "completed" or "completed" in (state.get("completed_stages") or []):
        return "Onboarding is complete. Start a new session only if you want to rebuild config."
    last_error = state.get("last_error")
    if last_error:
        return (
            f"Resume onboarding at {current}. Last error: {last_error}. "
            "Fix that step, then continue. Restart only if you want to discard saved progress."
        )
    return (
        f"Resume onboarding at {current}. Saved stages stay in place. "
        "Restart only if you want to discard saved progress."
    )


def status_payload(path):
    file_path = Path(path)
    if not file_path.exists():
        return {
            "incomplete": False,
            "completed_stages": [],
            "next_stage": "preflight",
            "current_stage": "preflight",
            "resume_prompt": (
                "No saved onboarding session. Start at preflight with a read-only check."
            ),
        }
    state = load_state(file_path, DEFAULT_GOAL, "config.draft.json")
    completed = state["completed_stages"]
    current = state["current_stage"]
    incomplete = current != "completed" and "completed" not in completed
    nxt = current if incomplete else "completed"
    if incomplete and current in completed:
        nxt = next_stage_after(completed)
    return {
        "incomplete": incomplete,
        "completed_stages": completed,
        "next_stage": nxt,
        "current_stage": current,
        "goal": state.get("goal"),
        "draft_config_path": state.get("draft_config_path"),
        "last_error": state.get("last_error"),
        "resume_prompt": resume_prompt(state),
        "updated_at": state.get("updated_at"),
    }


def build_proposal(following_path, lists_path, goal):
    users = following_users(read_json(following_path))
    list_info = []
    if lists_path:
        list_info = list_rows(read_json(lists_path))
    protected_ids, dormant_id, protected_notes, dormant_notes = classify_lists(list_info)
    keywords, pairs = propose_look_rules(users)
    known_counts = [
        user["followers_count"]
        for user in users
        if isinstance(user["followers_count"], int)
    ]
    big_count = sum(
        1 for count in known_counts if count >= DEFAULT_BIG_ACCOUNT_FOLLOWERS
    )
    draft = {
        "protected_list_ids": protected_ids,
        "dormant_list_id": dormant_id,
        "never_suggest": [],
        "big_account_followers": DEFAULT_BIG_ACCOUNT_FOLLOWERS,
        "daily_cap": DEFAULT_DAILY_CAP,
        "round_size": DEFAULT_ROUND_SIZE,
        "needs_look_keywords": keywords,
        "needs_look_patterns": [],
        "needs_look_pairs": pairs,
    }
    if protected_notes:
        protected_text = " ".join(protected_notes)
    elif lists_path:
        protected_text = (
            "No owned or followed list name looked like friends, family, vip, "
            "neighbours, keep, core, or team. Add ids yourself if you have keep lists."
        )
    else:
        protected_text = (
            "No lists file was given. protected_list_ids stays empty until you add keep lists."
        )
    if dormant_id:
        dormant_text = " ".join(dormant_notes)
        if len(dormant_notes) > 1:
            dormant_text += f" Using {dormant_id} as dormant_list_id."
    elif lists_path:
        dormant_text = (
            "No list name looked like dormant, inactive, or quiet. "
            "Set dormant_list_id before commit."
        )
    else:
        dormant_text = (
            "No lists file was given. Set dormant_list_id before commit."
        )
    if keywords:
        keyword_text = (
            "These words appear in more than one followed bio and are proposed as "
            "needs_look holds: " + ", ".join(keywords) + "."
        )
    else:
        keyword_text = (
            "No repeated bio words stood out. needs_look_keywords stays empty until you add holds."
        )
    rationale = {
        "protected_list_ids": protected_text,
        "dormant_list_id": dormant_text,
        "never_suggest": (
            "never_suggest starts empty so you can add handles you never want proposed."
        ),
        "big_account_followers": (
            f"Keep the default hold at {DEFAULT_BIG_ACCOUNT_FOLLOWERS} followers. "
            f"{big_count} followed accounts in this file are at or above that count."
        ),
        "daily_cap": (
            f"Start at {DEFAULT_DAILY_CAP} unfollows a day for goal {goal}. "
            "Raise later along 10, then 20, then 50, then 100 after you agree with the rounds."
        ),
        "round_size": (
            f"Show {DEFAULT_ROUND_SIZE} accounts per round so each review stays small."
        ),
        "needs_look_keywords": keyword_text,
        "needs_look_pairs": (
            "A pair holds a bio only when it has both a frequent domain word and a role word "
            "from those same bios."
            if pairs
            else "No domain-and-role pairs repeated often enough to propose."
        ),
        "needs_look_patterns": "needs_look_patterns stays empty. Add a regex only if you need one.",
    }
    summary = {
        "draft": draft,
        "goal": goal,
        "following_count": len(users),
        "list_count": len(list_info),
        "rationale": rationale,
    }
    return draft, summary


def cmd_propose(args):
    goal = args.goal or DEFAULT_GOAL
    if goal not in GOALS:
        raise ValueError("goal must be cleanup, grow_mutuals, or both_cautious")
    draft, summary = build_proposal(args.following, args.lists, goal)
    atomic_write_json(args.out_draft, draft)
    if args.state:
        state = load_state(args.state, goal, str(args.out_draft))
        state["goal"] = goal
        state["draft_config_path"] = str(args.out_draft)
        mark_stage(state, "audit_lists", "review_config")
        atomic_write_json(args.state, state)
        summary["state_path"] = str(args.state)
        summary["current_stage"] = state["current_stage"]
    summary["draft_path"] = str(args.out_draft)
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def cmd_commit(args):
    draft = validate_config(read_json(args.draft))
    atomic_write_json(args.out, draft)
    result = {"config_path": str(args.out), "committed": True}
    if args.state:
        state = load_state(args.state, DEFAULT_GOAL, str(args.draft))
        state["draft_config_path"] = str(args.draft)
        mark_stage(state, "review_config", "dry_run")
        atomic_write_json(args.state, state)
        result["state_path"] = str(args.state)
        result["current_stage"] = state["current_stage"]
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def cmd_status(args):
    print(json.dumps(status_payload(args.state), indent=2, sort_keys=True))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Propose, review, and commit a local xtend-bot config. "
            "Reads saved JSON only. Does not call X."
        )
    )
    sub = parser.add_subparsers(dest="command", required=True)

    propose = sub.add_parser("propose", help="Write config.draft.json from saved files")
    propose.add_argument("--following", required=True, help="Full following JSON file")
    propose.add_argument("--lists", help="Owned or followed lists JSON file")
    propose.add_argument("--state", help="Onboarding state JSON to update")
    propose.add_argument(
        "--out-draft",
        default="config.draft.json",
        help="Draft config path (default: config.draft.json)",
    )
    propose.add_argument(
        "--goal",
        choices=GOALS,
        default=DEFAULT_GOAL,
        help="Onboarding goal (default: both_cautious)",
    )

    commit = sub.add_parser("commit", help="Validate a draft and write config.json")
    commit.add_argument("--draft", required=True, help="Draft config JSON")
    commit.add_argument(
        "--out",
        default="config.json",
        help="Committed config path (default: config.json)",
    )
    commit.add_argument("--state", help="Onboarding state JSON to update")

    status = sub.add_parser("status", help="Print resumable onboarding status")
    status.add_argument("--state", required=True, help="Onboarding state JSON")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "propose":
            return cmd_propose(args)
        if args.command == "commit":
            return cmd_commit(args)
        return cmd_status(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

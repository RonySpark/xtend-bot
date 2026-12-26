#!/usr/bin/env python3
"""Build a stranger-audit prompt from a saved X timeline export, or verify cited post URLs."""

import argparse
import json
import re
import statistics
import sys
from pathlib import Path

DEFAULT_RECENT = 20
QUOTE_SNIPPET_LEN = 80
MEDIA_TYPES = ("photo", "video", "animated_gif")
STATUS_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]+)/status/(\d+)",
    re.IGNORECASE,
)
REQUIRED_PROFILE_FIELDS = ("username", "name", "description")
REQUIRED_PROFILE_COUNTS = ("followers_count", "following_count")


def read_json(path):
    file_path = Path(path)
    try:
        text = file_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"file not found: {file_path}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{file_path} is not valid JSON") from exc


def write_text(path, text):
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(text, encoding="utf-8")


def require_nonempty_string(value, where):
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{where} is missing or empty")
    return value


def require_count(value, where):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where} is missing or empty")
    return value


def unwrap_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError("profile must be an object")
    includes = profile.get("includes") if isinstance(profile.get("includes"), dict) else {}
    data = profile.get("data")
    if isinstance(data, dict):
        return data, includes
    return profile, includes


def parse_profile(raw_profile):
    data, includes = unwrap_profile(raw_profile)
    parsed = {}
    for field in REQUIRED_PROFILE_FIELDS:
        parsed[field] = require_nonempty_string(data.get(field), f"profile.{field}")
    metrics = data.get("public_metrics")
    if not isinstance(metrics, dict):
        raise ValueError("profile.public_metrics is missing or empty")
    parsed["public_metrics"] = {
        field: require_count(metrics.get(field), f"profile.public_metrics.{field}")
        for field in REQUIRED_PROFILE_COUNTS
    }
    pinned_id = data.get("pinned_post_id")
    if pinned_id is None or pinned_id == "":
        parsed["pinned_post_id"] = None
    else:
        parsed["pinned_post_id"] = str(pinned_id)
    parsed["id"] = str(data["id"]) if data.get("id") not in (None, "") else None
    return parsed, includes


def post_id(post, where):
    if not isinstance(post, dict):
        raise ValueError(f"{where} is not an object")
    value = post.get("id")
    if value is None or str(value) == "":
        raise ValueError(f"{where} needs id")
    return str(value)


def index_posts(posts, where):
    if posts is None:
        return {}
    if not isinstance(posts, list):
        raise ValueError(f"{where} must be a list")
    indexed = {}
    for index, post in enumerate(posts):
        pid = post_id(post, f"{where}[{index}]")
        indexed[pid] = post
    return indexed


def referenced_items(post):
    refs = post.get("referenced_tweets")
    if refs is None:
        refs = post.get("referenced_posts")
    if refs is None:
        return []
    if not isinstance(refs, list):
        raise ValueError(f"post {post.get('id')} referenced_tweets must be a list")
    return refs


def lookup_marks_reply(lookups, pid):
    if lookups is None:
        return False
    if isinstance(lookups, dict):
        entry = lookups.get(pid)
        if entry is None and pid.isdigit():
            entry = lookups.get(int(pid))
        return lookup_entry_is_reply(entry)
    if isinstance(lookups, list):
        for entry in lookups:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id", entry.get("post_id"))
            if entry_id is not None and str(entry_id) == pid:
                return lookup_entry_is_reply(entry)
        return False
    raise ValueError("reply_metadata_lookups must be an object or a list")


def lookup_entry_is_reply(entry):
    if entry is True:
        return True
    if not isinstance(entry, dict):
        return False
    if entry.get("is_reply") is True or entry.get("reply") is True:
        return True
    if entry.get("in_reply_to_user_id") not in (None, ""):
        return True
    refs = entry.get("referenced_tweets") or entry.get("referenced_posts") or []
    if isinstance(refs, list):
        for ref in refs:
            if isinstance(ref, dict) and ref.get("type") == "replied_to":
                return True
    return False


def is_reply(post, lookups):
    pid = str(post["id"])
    for ref in referenced_items(post):
        if isinstance(ref, dict) and ref.get("type") == "replied_to":
            return True
    reply_user = post.get("in_reply_to_user_id")
    if reply_user not in (None, ""):
        return True
    conversation_id = post.get("conversation_id")
    if conversation_id not in (None, "") and str(conversation_id) != pid:
        return True
    return lookup_marks_reply(lookups, pid)


def full_text(post):
    for key in ("note_tweet", "note_post"):
        note = post.get(key)
        if isinstance(note, dict):
            note_text = note.get("text")
            if isinstance(note_text, str) and note_text != "":
                return note_text
    text = post.get("text")
    if isinstance(text, str):
        return text
    return ""


def metric_count(post, name):
    metrics = post.get("public_metrics")
    if not isinstance(metrics, dict):
        return 0
    value = metrics.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def post_metrics(post):
    return {
        "views": metric_count(post, "impression_count"),
        "likes": metric_count(post, "like_count"),
        "replies": metric_count(post, "reply_count"),
        "reposts": metric_count(post, "retweet_count"),
        "quotes": metric_count(post, "quote_count"),
        "bookmarks": metric_count(post, "bookmark_count"),
    }


def length_bucket(text):
    size = len(text)
    if size < 90:
        return "short"
    if size <= 280:
        return "medium"
    return "long"


def is_quote(post):
    for ref in referenced_items(post):
        if isinstance(ref, dict) and ref.get("type") == "quoted":
            return True
    return False


def quoted_id(post):
    for ref in referenced_items(post):
        if isinstance(ref, dict) and ref.get("type") == "quoted" and ref.get("id") is not None:
            return str(ref["id"])
    return None


def snippet(text):
    compact = " ".join(text.split())
    if len(compact) <= QUOTE_SNIPPET_LEN:
        return compact
    return compact[: QUOTE_SNIPPET_LEN - 3] + "..."


def index_users(users):
    indexed = {}
    if not isinstance(users, list):
        return indexed
    for user in users:
        if isinstance(user, dict) and user.get("id") is not None:
            indexed[str(user["id"])] = user
    return indexed


def index_media(media):
    indexed = {}
    if not isinstance(media, list):
        return indexed
    for item in media:
        if isinstance(item, dict) and item.get("media_key"):
            indexed[str(item["media_key"])] = item
    return indexed


def media_types_for(post, media_by_key):
    attachments = post.get("attachments")
    if not isinstance(attachments, dict):
        return []
    keys = attachments.get("media_keys") or []
    if not isinstance(keys, list):
        return []
    types = []
    for key in keys:
        item = media_by_key.get(str(key))
        if isinstance(item, dict) and item.get("type") in MEDIA_TYPES:
            types.append(item["type"])
    return types


def quoted_summary(post, referenced_by_id, users_by_id):
    qid = quoted_id(post)
    if qid is None:
        return None
    quoted = referenced_by_id.get(qid)
    if not isinstance(quoted, dict):
        return None
    author_id = quoted.get("author_id")
    user = users_by_id.get(str(author_id)) if author_id is not None else None
    handle = None
    if isinstance(user, dict) and isinstance(user.get("username"), str) and user["username"]:
        handle = user["username"]
    elif isinstance(quoted.get("username"), str) and quoted["username"]:
        handle = quoted["username"]
    if not handle:
        return None
    return f"@{handle}: {snippet(full_text(quoted))}"


def created_sort_key(post):
    created = post.get("created_at")
    if not isinstance(created, str) or created == "":
        raise ValueError(f"post {post.get('id')} needs created_at")
    return (created, str(post["id"]))


def drop_superseded_edits(posts):
    standalone_ids = {str(post["id"]) for post in posts}
    kept = []
    dropped = 0
    for post in posts:
        history = post.get("edit_history_tweet_ids")
        if history is None:
            history = post.get("edit_history_post_ids")
        if isinstance(history, list) and len(history) > 1:
            latest = str(history[-1])
            if str(post["id"]) != latest and latest in standalone_ids:
                dropped += 1
                continue
        kept.append(post)
    return kept, dropped


def assert_clean(posts, lookups):
    replies = [str(post["id"]) for post in posts if is_reply(post, lookups)]
    if replies:
        raise ValueError(f"replies remaining after clean: {', '.join(replies)}")
    at_prefixed = [
        str(post["id"]) for post in posts if full_text(post).lstrip().startswith("@")
    ]
    if at_prefixed:
        raise ValueError(f"@-prefixed standalone posts remaining: {', '.join(at_prefixed)}")
    ids = [str(post["id"]) for post in posts]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate post IDs remaining after clean")
    empty = [str(post["id"]) for post in posts if full_text(post).strip() == ""]
    if empty:
        raise ValueError(f"empty post texts remaining: {', '.join(empty)}")


def pct(part, whole):
    if whole == 0:
        return 0.0
    return round(part * 100.0 / whole, 2)


def slice_stats(posts):
    count = len(posts)
    if count == 0:
        return {
            "count": 0,
            "total_views": 0,
            "median_views": 0,
            "mean_views": 0.0,
            "max_views": 0,
            "likes": 0,
            "like_view_pct": 0.0,
            "replies": 0,
            "reposts": 0,
            "quotes": 0,
            "bookmarks": 0,
            "bookmark_view_pct": 0.0,
        }
    views = [post["metrics"]["views"] for post in posts]
    likes = sum(post["metrics"]["likes"] for post in posts)
    replies = sum(post["metrics"]["replies"] for post in posts)
    reposts = sum(post["metrics"]["reposts"] for post in posts)
    quotes = sum(post["metrics"]["quotes"] for post in posts)
    bookmarks = sum(post["metrics"]["bookmarks"] for post in posts)
    total_views = sum(views)
    median_views = statistics.median(views)
    if isinstance(median_views, float):
        median_views = round(median_views, 2)
    return {
        "count": count,
        "total_views": total_views,
        "median_views": median_views,
        "mean_views": round(statistics.mean(views), 2),
        "max_views": max(views),
        "likes": likes,
        "like_view_pct": pct(likes, total_views),
        "replies": replies,
        "reposts": reposts,
        "quotes": quotes,
        "bookmarks": bookmarks,
        "bookmark_view_pct": pct(bookmarks, total_views),
    }


def zero_engagement_counts(posts):
    zero_likes = 0
    zero_replies = 0
    zero_shares = 0
    zero_bookmarks = 0
    zero_all = 0
    for post in posts:
        metrics = post["metrics"]
        likes = metrics["likes"]
        replies = metrics["replies"]
        shares = metrics["reposts"] + metrics["quotes"]
        bookmarks = metrics["bookmarks"]
        if likes == 0:
            zero_likes += 1
        if replies == 0:
            zero_replies += 1
        if shares == 0:
            zero_shares += 1
        if bookmarks == 0:
            zero_bookmarks += 1
        if likes == 0 and replies == 0 and shares == 0 and bookmarks == 0:
            zero_all += 1
    return {
        "zero_likes": zero_likes,
        "zero_replies": zero_replies,
        "zero_shares": zero_shares,
        "zero_bookmarks": zero_bookmarks,
        "zero_all_engagement": zero_all,
    }


def compute_stats(posts, recent):
    recent_posts = posts[:recent]
    originals = [post for post in posts if not post["is_quote"]]
    quotes = [post for post in posts if post["is_quote"]]
    with_media = [post for post in posts if post["media_types"]]
    text_only = [post for post in posts if not post["media_types"]]
    short = [post for post in posts if post["length_bucket"] == "short"]
    medium = [post for post in posts if post["length_bucket"] == "medium"]
    long = [post for post in posts if post["length_bucket"] == "long"]
    return {
        "all": slice_stats(posts),
        "recent": slice_stats(recent_posts),
        "originals": slice_stats(originals),
        "quotes": slice_stats(quotes),
        "with_media": slice_stats(with_media),
        "text_only": slice_stats(text_only),
        "short": slice_stats(short),
        "medium": slice_stats(medium),
        "long": slice_stats(long),
        "zero_engagement": zero_engagement_counts(posts),
        "recent_n": recent,
    }


def normalize_post(post, username, media_by_key, referenced_by_id, users_by_id):
    text = full_text(post)
    media_types = media_types_for(post, media_by_key)
    pid = str(post["id"])
    return {
        "id": pid,
        "created_at": post["created_at"],
        "text": text,
        "url": f"https://x.com/{username}/status/{pid}",
        "is_quote": is_quote(post),
        "media_types": media_types,
        "quoted": quoted_summary(post, referenced_by_id, users_by_id),
        "metrics": post_metrics(post),
        "char_length": len(text),
        "length_bucket": length_bucket(text),
    }


def find_pinned_post(pinned_id, profile_includes, posts_by_id):
    include_posts = []
    if isinstance(profile_includes, dict):
        raw = profile_includes.get("posts")
        if raw is None:
            raw = profile_includes.get("tweets")
        if isinstance(raw, list):
            include_posts = raw
    for post in include_posts:
        if isinstance(post, dict) and str(post.get("id")) == pinned_id:
            return post
    if pinned_id in posts_by_id:
        return posts_by_id[pinned_id]
    raise ValueError(f"pinned post {pinned_id} is missing from profile.includes.posts and posts")


def normalize_pinned(post, username, media_by_key, referenced_by_id, users_by_id):
    if post is None:
        return None
    if not isinstance(post.get("created_at"), str) or post.get("created_at") == "":
        created_at = None
    else:
        created_at = post["created_at"]
    text = full_text(post)
    if text.strip() == "":
        raise ValueError(f"pinned post {post.get('id')} has empty text")
    pid = str(post["id"])
    return {
        "id": pid,
        "created_at": created_at,
        "text": text,
        "url": f"https://x.com/{username}/status/{pid}",
        "is_quote": is_quote(post),
        "media_types": media_types_for(post, media_by_key),
        "quoted": quoted_summary(post, referenced_by_id, users_by_id),
        "metrics": post_metrics(post),
        "char_length": len(text),
        "length_bucket": length_bucket(text),
    }


def referenced_index(includes):
    if not isinstance(includes, dict):
        return {}
    for key in ("referenced_posts", "tweets", "posts"):
        raw = includes.get(key)
        if isinstance(raw, list):
            return index_posts(raw, f"includes.{key}")
    return {}


def clean_export(payload, recent=DEFAULT_RECENT):
    if not isinstance(payload, dict):
        raise ValueError("input JSON must be an object")
    if recent < 1:
        raise ValueError("--recent must be at least 1")
    profile, profile_includes = parse_profile(payload.get("profile"))
    raw_posts = payload.get("posts")
    if not isinstance(raw_posts, list):
        raise ValueError("posts must be a list")
    lookups = payload.get("reply_metadata_lookups")
    includes = payload.get("includes") if isinstance(payload.get("includes"), dict) else {}
    media_by_key = index_media(includes.get("media"))
    users_by_id = index_users(includes.get("users"))
    referenced_by_id = referenced_index(includes)

    parsed_posts = []
    seen_ids = set()
    for index, post in enumerate(raw_posts):
        pid = post_id(post, f"posts[{index}]")
        if pid in seen_ids:
            raise ValueError(f"duplicate post id in input: {pid}")
        seen_ids.add(pid)
        parsed_posts.append(post)

    posts_by_id = {str(post["id"]): post for post in parsed_posts}
    standalone = []
    dropped_replies = 0
    for post in parsed_posts:
        if is_reply(post, lookups):
            dropped_replies += 1
            continue
        standalone.append(post)

    standalone, dropped_edits = drop_superseded_edits(standalone)
    assert_clean(standalone, lookups)
    standalone.sort(key=created_sort_key, reverse=True)

    username = profile["username"]
    clean_posts = [
        normalize_post(post, username, media_by_key, referenced_by_id, users_by_id)
        for post in standalone
    ]

    pinned = None
    if profile["pinned_post_id"] is not None:
        pinned_raw = find_pinned_post(
            profile["pinned_post_id"], profile_includes, posts_by_id
        )
        pinned = normalize_pinned(
            pinned_raw, username, media_by_key, referenced_by_id, users_by_id
        )

    stats = compute_stats(clean_posts, recent)
    return {
        "profile": profile,
        "pinned_post": pinned,
        "recent": recent,
        "dropped_replies": dropped_replies,
        "dropped_superseded_edits": dropped_edits,
        "posts": clean_posts,
        "stats": stats,
    }


def format_stats_block(title, stats):
    lines = [
        f"### {title}",
        f"- Count: {stats['count']}",
        f"- Total views: {stats['total_views']}",
        f"- Median views: {stats['median_views']}",
        f"- Mean views: {stats['mean_views']}",
        f"- Max views: {stats['max_views']}",
        f"- Likes: {stats['likes']}",
        f"- Like/view %: {stats['like_view_pct']}",
        f"- Replies: {stats['replies']}",
        f"- Reposts: {stats['reposts']}",
        f"- Quotes: {stats['quotes']}",
        f"- Bookmarks: {stats['bookmarks']}",
        f"- Bookmark/view %: {stats['bookmark_view_pct']}",
    ]
    return "\n".join(lines)


def format_post_block(post, index):
    lines = [
        f"### {index}. {post['url']}",
        f"- Created: {post['created_at']}",
        f"- Views: {post['metrics']['views']}",
        f"- Likes: {post['metrics']['likes']}",
        f"- Replies: {post['metrics']['replies']}",
        f"- Reposts: {post['metrics']['reposts']}",
        f"- Quotes: {post['metrics']['quotes']}",
        f"- Bookmarks: {post['metrics']['bookmarks']}",
        f"- Length: {post['char_length']} ({post['length_bucket']})",
    ]
    if post["media_types"]:
        lines.append(f"- Media: {', '.join(post['media_types'])}")
    else:
        lines.append("- Media: none")
    if post["quoted"]:
        lines.append(f"- Quoted: {post['quoted']}")
    lines.append("")
    lines.append(post["text"])
    return "\n".join(lines)


def render_prompt(cleaned):
    profile = cleaned["profile"]
    pinned = cleaned["pinned_post"]
    stats = cleaned["stats"]
    recent_n = cleaned["recent"]
    posts = cleaned["posts"]
    lens_a = posts[:recent_n]
    lens_b = posts[recent_n:]
    lines = [
        "# Stranger audit",
        "",
        "You are a stranger. You have never met this account and you have no insider notes.",
        "Use only the public profile, pinned post, verified stats, and Posts-tab posts below.",
        "Do not invent posts, metrics, or URLs. Cite posts only with the URLs given here.",
        "",
        "## Profile",
        f"- Handle: @{profile['username']}",
        f"- Name: {profile['name']}",
        f"- Bio: {profile['description']}",
        f"- Followers: {profile['public_metrics']['followers_count']}",
        f"- Following: {profile['public_metrics']['following_count']}",
        "",
        "## Pinned post",
    ]
    if pinned is None:
        lines.append("none")
    else:
        lines.append(format_post_block(pinned, 1).replace("### 1. ", "### ", 1))
    lines.extend(
        [
            "",
            "## Verified stats",
            f"Standalone Posts-tab posts after cleaning: {len(posts)}.",
            f"Dropped replies: {cleaned['dropped_replies']}.",
            f"Dropped superseded edits: {cleaned['dropped_superseded_edits']}.",
            "",
            format_stats_block("All standalone posts", stats["all"]),
            "",
            format_stats_block(f"Last {recent_n} Posts-tab posts", stats["recent"]),
            "",
            format_stats_block("Originals only", stats["originals"]),
            "",
            format_stats_block("Quote posts only", stats["quotes"]),
            "",
            format_stats_block("With media", stats["with_media"]),
            "",
            format_stats_block("Text-only", stats["text_only"]),
            "",
            format_stats_block("Short posts (<90 characters)", stats["short"]),
            "",
            format_stats_block("Medium posts (90-280 characters)", stats["medium"]),
            "",
            format_stats_block("Long posts (>280 characters)", stats["long"]),
            "",
            "### Zero-engagement floor",
            f"- 0 likes: {stats['zero_engagement']['zero_likes']}",
            f"- 0 replies: {stats['zero_engagement']['zero_replies']}",
            f"- 0 shares (reposts + quotes): {stats['zero_engagement']['zero_shares']}",
            f"- 0 bookmarks: {stats['zero_engagement']['zero_bookmarks']}",
            f"- 0 across all engagement metrics: {stats['zero_engagement']['zero_all_engagement']}",
            "",
            f"## Lens A: last {recent_n} Posts-tab posts",
            "",
        ]
    )
    if not lens_a:
        lines.append("none")
    else:
        for index, post in enumerate(lens_a, start=1):
            lines.append(format_post_block(post, index))
            lines.append("")
    lines.extend(["## Lens B: remaining Posts-tab posts", ""])
    if not lens_b:
        lines.append("none")
    else:
        for index, post in enumerate(lens_b, start=1):
            lines.append(format_post_block(post, index))
            lines.append("")
    lines.extend(
        [
            "## Task",
            "Audit this account as a first-time visitor.",
            "Say who the account appears to be, what a stranger would understand from the Posts tab,",
            "and which public posts support that reading. Quote only the text and URLs above.",
            "",
        ]
    )
    return "\n".join(lines)


def known_post_ids(cleaned):
    ids = {str(post["id"]) for post in cleaned.get("posts") or []}
    pinned = cleaned.get("pinned_post")
    if isinstance(pinned, dict) and pinned.get("id") is not None:
        ids.add(str(pinned["id"]))
    return ids


def cited_status_ids(report_text):
    found = []
    seen = set()
    for match in STATUS_URL_RE.finditer(report_text):
        pid = match.group(2)
        if pid not in seen:
            seen.add(pid)
            found.append(pid)
    return found


def verify_report(cleaned, report_text):
    if not isinstance(cleaned, dict):
        raise ValueError("clean posts JSON must be an object")
    known = known_post_ids(cleaned)
    cited = cited_status_ids(report_text)
    unknown = [pid for pid in cited if pid not in known]
    return {
        "cited": len(cited),
        "known": len(cited) - len(unknown),
        "unknown_ids": unknown,
    }


def build_command(args):
    payload = read_json(args.input)
    cleaned = clean_export(payload, recent=args.recent)
    prompt = render_prompt(cleaned)
    write_text(args.out_prompt, prompt)
    if args.out_json:
        write_text(args.out_json, json.dumps(cleaned, indent=2) + "\n")
    summary = {
        "posts": len(cleaned["posts"]),
        "dropped_replies": cleaned["dropped_replies"],
        "dropped_superseded_edits": cleaned["dropped_superseded_edits"],
        "recent": cleaned["recent"],
        "pinned_post_id": None
        if cleaned["pinned_post"] is None
        else cleaned["pinned_post"]["id"],
        "out_prompt": str(Path(args.out_prompt)),
    }
    if args.out_json:
        summary["out_json"] = str(Path(args.out_json))
    print(json.dumps(summary))
    return 0


def verify_command(args):
    cleaned = read_json(args.clean_posts)
    try:
        report_text = Path(args.report).read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ValueError(f"file not found: {args.report}") from exc
    result = verify_report(cleaned, report_text)
    if result["unknown_ids"]:
        print(
            "unknown post ids: " + ", ".join(result["unknown_ids"]),
            file=sys.stderr,
        )
        return 1
    print(f"cited {result['cited']} URLs; {result['known']} known post ids")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Build a stranger-audit prompt from a saved X timeline export, "
            "or verify that a report cites only known post URLs."
        )
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    build = sub.add_parser("build", help="Clean a timeline export and write an audit prompt")
    build.add_argument("input", help="Path to the timeline JSON export (read only)")
    build.add_argument("--out-prompt", required=True, help="Markdown prompt to write")
    build.add_argument("--out-json", help="Optional normalized clean-posts JSON to write")
    build.add_argument(
        "--recent",
        type=int,
        default=DEFAULT_RECENT,
        help="How many newest Posts-tab posts belong to Lens A (default: 20)",
    )

    verify = sub.add_parser("verify", help="Check report URLs against clean-posts JSON")
    verify.add_argument("clean_posts", help="Normalized JSON written by build --out-json")
    verify.add_argument("report", help="Markdown report that cites post URLs")

    args = parser.parse_args(argv)
    try:
        if args.mode == "build":
            return build_command(args)
        return verify_command(args)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

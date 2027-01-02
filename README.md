# xtend-bot

XTend: tend to your most loyal followers on X and extend your reach through genuine conversation.

XTend exists to keep genuine connection and communication with your most loyal followers, and to extend your reach on X in an organic way. Nothing here is fake or spammy. The tools that show who engages, audit how a stranger reads your profile, and safely clean up dead follows serve that purpose.

## First session

Ask Grok Bot to follow `skills/onboarding/SKILL.md`. Connect your own X account with the Grok Bot X connection. Do not create or paste API keys. The first session stays read-only on X.

1. The bot says it will look at your account and show how it reads to a stranger, and that it will not change anything.
2. It sends a short summary of your bio, recent posts, followers, following, mutuals, and who actually engages.
3. It walks through a stranger reading of the profile, one short result at a time.
4. It checks who engaged with those posts.
5. Cleanup settings come up only if you ask to clean up who you follow. Each question has a default. Previews use an unsaved draft. Nothing is saved or written to X without a yes.

The local tools read JSON saved in the bot's working folder. They do not call X. A dry run on the sample files needs no saved setup:

```bash
python3 tools/stranger_audit.py build tests/fixtures/stranger_audit_timeline.json --out-prompt audit-prompt.md --out-json clean-posts.json --recent 20
```

`config.json`, `config.draft.json`, and `onboarding_state.json` stay on your machine. Git ignores those files.

## Store

`schema.sql` holds the tables. This version has `accounts`, `snapshots`, `posts`, `engagements`, and `list_members`. The ingest tools create the database file and apply that schema. On an older file, ingest adds `posts.reference_type` when that column is missing, adds `accounts.i_muted` and `accounts.i_blocked` as 0 when those columns are missing, and adds `accounts.description` and `accounts.last_post_checked_at` when those columns are missing. Rows already in `posts` keep a null `reference_type` until you load their posts page again. Accounts already in the file stay with both mute and block flags at 0 until you load a mute or block list.

## Run the tests

```bash
python -m pip install pytest
python -m pytest
```

The tests use made-up accounts such as `sample_user_1`. They do not use the network.

## Load a followers, following, mute, or block file

Save the full followers, following, mute, or block list as one JSON file, then run:

```bash
python tools/ingest_followers.py --db xtend.db --file tests/fixtures/followers_day1.json --list followers
```

Use `--list following` for a following list, `--list muted` for accounts the owner has muted, and `--list blocked` for accounts the owner has blocked. `--list muted` turns on `i_muted`. `--list blocked` turns on `i_blocked`. The tool does not record who muted or blocked the owner. The command prints one JSON summary. It does not change the JSON file. Running it again on the same file and the same day keeps the same row counts.

A file whose `meta.next_token` is set is one page, not the full list. The command exits with an error and leaves the database unchanged. Load all pages into the file and leave out `next_token`.

`--list protected` and `--list dormant` record membership for one list id. Pass `--list-id` with the id from your local config. Those commands do not change follow, mute, or block flags. Importing one protected list does not remove members of another list id. A `description` on a user is stored when the file includes one. A file that omits `description` leaves the stored bio.

Propose `config.json` with `tools/propose_config.py`, or copy `config.example.json` if you already know the list ids. `config.json` is gitignored. The example file has placeholders only.

An account that was in an earlier full list and is missing from a later one is stored with that relationship turned off. A snapshot row stores `follows_me` and `i_follow`. Mute and block stay on the account.

`skills/ingest-followers/SKILL.md` says when a bot should run the tool and what the JSON means.

## Load posts and engagements

Save a raw X API v2 user posts page, then run:

```bash
python tools/ingest_posts.py --db xtend.db --file tests/fixtures/posts_page.json --kind posts --owner 1000 --date 2026-01-03
```

Save a likes, reposts, quotes, or replies page for one post, then run:

```bash
python tools/ingest_posts.py --db xtend.db --file tests/fixtures/likes_page.json --kind like --post 2001 --date 2026-01-03
```

`--kind` is `like`, `repost`, `quote`, or `reply`. The command prints one JSON summary. It does not change the JSON file. Running it again on the same file keeps the same row counts. A page does not remove rows that are absent from that file. Each reply and each quote keeps its own post id, so two from the same account on one post are two rows. A reply further down the thread is stored on the root post when its `conversation_id` matches `--post`. Likes and reposts stay one row per account per post.

A like page is one `GET /2/tweets/:id/liking_users` response for that post. Save every page. Load each page with `--kind like` and `--post`, or import a directory of those pages:

```bash
python tools/import_liking_users.py --db xtend.db --dir likes --out likes_ready --date 2026-01-03
```

Name the first page `{x_post_id}.json` and each later page `{x_post_id}.page2.json`, `{x_post_id}.page3.json`, and so on. A page with `meta.next_token` needs the next file. `--out` writes one combined liking_users page per post in the shape `ingest_posts.py` already accepts. Aggregate like totals, with a count per account and no post id, are refused. The tool does not invent which post a like belonged to.

`skills/import-liking-users/SKILL.md` says when a bot should run the tool and what the JSON means.

A plain repost is stored with `is_repost` 1 and `reference_type` none. The owner's reply is `reference_type` reply, and the owner's quote is `reference_type` quote. A post with no reply and no quote is `reference_type` none. A null `reference_type` means that row has not been loaded since the column was added. Load the saved posts page again to fill it. A post absent from that page stays null. An engagement page whose post is not already in the store is refused, and no engagement row is written.

`skills/ingest-posts/SKILL.md` says when a bot should run the tool and what the JSON means.

## Score neighbours

```bash
python tools/score_neighbours.py --db xtend.db --since 2026-01-01T00:00:00Z --until 2026-01-08T00:00:00Z
```

The command reads the database and does not change it. It prints one JSON object with two lists. `standalone_originals` ranks accounts that engaged with posts whose `reference_type` is none. `non_reposts` ranks accounts that engaged with every post where `is_repost` is 0. Both lists use the same weights and the same reply cap. A plain repost is in neither list. At most 3 distinct replies from one account on one post count. Default weights are X's home-mixer probability coefficients (like 0.708, repost 1.0, quote 7.0, and reply 5.0), reused as a local heuristic. They multiply a predicted probability in the ranker, not a count of engagements. The defaults are pinned to x-algorithm `303c941a`, [home-mixer/params/param.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/home-mixer/params/param.rs#L558) line 558, [vm-ranker/params.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/vm-ranker/params.rs#L47) line 47, and [xai-value-model/scoring.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/xai-value-model/scoring.rs#L216) line 216.

The neighbour sum stays on the four per-user signals X's API exposes (`like`, `repost`, `quote`, `reply`). Default-on ranker heads it omits at x-algorithm `303c941a` are share 2.118, share via DM 5.0, share via copy link 20.0, follow author 4.0 ([home-mixer/params/param.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/home-mixer/params/param.rs#L544-L575) lines 544-575), and post video 25.0 ([home-mixer/params/param.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/home-mixer/params/param.rs#L583-L588) lines 583-588). Copy-link share outweighs quote in the ranker, so a local neighbour rank can differ from For You value.

A received report or "not interested" is not a count penalty: X's negative signals scale a predicted probability, they are not counts.

Accounts with `i_muted` or `i_blocked` set are left out of both lists before any score is added. A database that has neither column ranks every account.

`unknown_posts` counts in-window posts with `is_repost` 0 whose `reference_type` is null. When the column is missing, every in-window non-repost is unknown. Unknown posts are left out of `standalone_originals` and included in `non_reposts`.

For You drops replies and reposts from authors the viewer does not follow (`EnablePhoenixOonReplies` is false). Quotes are not removed by that filter. The OON filter also drops replies with no loaded ancestors, even when the author is in-network. The drop is pinned to x-algorithm `303c941a`, [home-mixer/filters/oon_retweet_reply_filter.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/home-mixer/filters/oon_retweet_reply_filter.rs#L15-L28) lines 15-28 and [home-mixer/params/param.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/home-mixer/params/param.rs#L74-L83) lines 74-83. Out-of-network candidates that get through are multiplied by `OonWeightFactor` 0.75, pinned to [vm-ranker/params.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/vm-ranker/params.rs#L301-L306) lines 301-306 and [xai-value-model/scoring.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/xai-value-model/scoring.rs#L416-L424) lines 416-424. A reply or repost from an account the viewer follows is also multiplied by 0.75, while an in-network original or quote is not (`EnableOonRescoreForInNetworkRepliesRetweets` is true, [vm-ranker/params.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/vm-ranker/params.rs#L277-L282) lines 277-282). The neighbour sum does not apply that factor.

For You drops candidates older than 48h, and the neighbour `--since`/`--until` window is not that cap. That cap is `MAX_POST_AGE`, pinned to x-algorithm `303c941a`, [home-mixer/params/config.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/home-mixer/params/config.rs#L42) line 42 and [home-mixer/filters/age_filter.rs](https://github.com/xai-org/x-algorithm/blob/303c941ad2758d42e51c1224782d25782e9dcdb6/home-mixer/filters/age_filter.rs#L17-L29) lines 17-29.

`skills/score-neighbours/SKILL.md` says when a bot should run the tool.

## Propose a local config

`tools/propose_config.py` reads saved following and list JSON. It does not call X. `propose` writes `config.draft.json` and prints a rationale for each field. A file whose `meta.next_token` is set is one page. The command exits 1 and leaves existing draft and state files unchanged.

```bash
python3 tools/propose_config.py propose --following following.json --lists lists.json --state onboarding_state.json --out-draft config.draft.json --goal both_cautious
python3 tools/propose_config.py commit --draft config.draft.json --out config.json --state onboarding_state.json
python3 tools/propose_config.py status --state onboarding_state.json
```

`--goal` is `cleanup`, `grow_mutuals`, or `both_cautious`. Day-1 `daily_cap` starts at 10 and `round_size` starts at 5. `commit` checks required fields and types. Caps and `round_size` must be greater than 0. An invalid draft exits 1 and leaves `config.json` unchanged. `status` prints whether setup is unfinished, which stages are done, the next stage, and a resume prompt.

`skills/onboarding/SKILL.md` starts with a read-only look at the account. This propose tool is only for a later cleanup draft, after the person asks to clean up who they follow.

## Unfollow candidates

The rounds command reads the database and does not change it. It does not unfollow, follow, mute, post, or message. Candidates are accounts the owner follows. Silence buckets come first (`2y+`, then `1-2y`, then `6-12m`), oldest post first. Accounts that do not follow back and are not silent are a separate group after those buckets. A configured dormant list is not protection: those accounts are tagged `dormant` and, when they are not already in a silence or no-follow-back group, listed after it.

Never suggested: members of the configured protected lists, accounts at or above `big_account_followers`, accounts the owner muted or blocked, and handles in `never_suggest`. A missing follower count is flagged `unknown_followers` and left out of the rounds. Bio holds come from config: `needs_look_keywords` are whole-word matches, `needs_look_patterns` are regular expressions, and `needs_look_pairs` flag a bio only when it contains both a listed keyword and a listed role. Those lists default to empty, so each user chooses which areas, companies, or roles to hold. A matching bio is flagged `needs_look`, shown, and left out of the rounds. If a configured protected or dormant list id has no rows in the store, the command exits with an error and names that id. `daily_cap` and `round_size` come from the config. `--cap` overrides `daily_cap` for that run, including higher limits such as 50 or 100, which become 10 or 20 rounds when `round_size` is 5. The example config keeps `daily_cap` at 20. `--easiest-first` puts `no_follow_back` accounts first, then silent mutuals, and within each bucket prefers accounts that do not follow back. `--decisions PATH` reads a JSON log and leaves out every handle or user id in `unfollowed`, `keep`, `kept`, `parked`, or `dormant_friends` from both the rounds and the needs-look list. A missing or invalid decisions file exits with an error.

```bash
python tools/unfollow_candidates.py --db xtend.db --config config.json --as-of 2026-12-16
python tools/unfollow_candidates.py --db xtend.db --config config.json --as-of 2026-12-16 --cap 50 --easiest-first --decisions decisions.json
```

There is no timeline client in this repo. Last post dates are loaded from a local JSON or CSV file, or from posts already in the store. Each run checks at most `--limit` followed accounts, skips rows checked within `--fresh-days`, and can resume on the next run.

```bash
python tools/load_last_posts.py --db xtend.db --file last_posts.csv --date 2026-12-16 --limit 50
```

`skills/unfollow-candidates/SKILL.md` and `skills/load-last-posts/SKILL.md` say when a bot should run the tools.

## Check the database

```bash
python tools/db_lint.py --db xtend.db
```

The command reads the SQLite file and `schema.sql`. It prints one line per problem and does not change the file. Exit code 0 means the checks are clean.

`skills/db-lint/SKILL.md` says when a bot should run the tool.

## Stranger audit

Save a timeline export with `profile`, `posts`, and optional `includes` and `reply_metadata_lookups`, then run:

```bash
python3 tools/stranger_audit.py build tests/fixtures/stranger_audit_timeline.json --out-prompt audit-prompt.md --out-json clean-posts.json --recent 20
```

The command drops replies and superseded edit drafts, keeps full `note_tweet` or `note_post` text, and writes a stranger-audit prompt plus optional normalized JSON. It does not use the network. After a report cites post URLs, check those ids:

```bash
python3 tools/stranger_audit.py verify clean-posts.json report.md
```

`verify` exits 0 when every cited `x.com` or `twitter.com` status id is in the clean JSON, including the pinned post. Unknown ids are listed and the command exits 1.

To see which stored audience segments engaged with those cleaned posts:

```bash
python3 tools/stranger_audit.py audience clean-posts.json --db xtend.db --good-neighbours neighbours.json --good-neighbours-list sample-list --out-json audience.json --out-md audience.md
```

`audience` reads the database and does not change it. It matches clean post ids to `posts.x_post_id`, drops muted, blocked, and self-engagements, caps replies at 3, and reports coverage, relationship segments, Good Neighbours, top posts, and top engagers. `--good-neighbours` accepts `{"neighbours": [{"id": "...", "username": "..."}]}` or a flat list of handles or user objects. `--good-neighbours-list` reads one `list_id` from `list_members`. If you omit both `--out-json` and `--out-md`, the command prints the JSON summary.

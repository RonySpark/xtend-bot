# xtend-bot

XTend keeps a creator's X followers real and grows genuine conversations.

This repo is a tool chest. Each tool does one job from the command line and uses one shared SQLite file.

## Store

`schema.sql` holds the tables. This version has `accounts`, `snapshots`, `posts`, and `engagements`. The ingest tools create the database file and apply that schema. On an older file, ingest adds `posts.reference_type` when that column is missing. Rows already in `posts` keep a null `reference_type` until you load their posts page again.

## Run the tests

```bash
python -m pip install pytest
python -m pytest
```

The tests use made-up accounts such as `sample_user_1`. They do not use the network.

## Load a followers or following file

Save the full followers or following list as one JSON file, then run:

```bash
python tools/ingest_followers.py --db xtend.db --file tests/fixtures/followers_day1.json --list followers
```

Use `--list following` for a following list. The command prints one JSON summary. It does not change the JSON file. Running it again on the same file and the same day keeps the same row counts.

A file whose `meta.next_token` is set is one page, not the full list. The command exits with an error and leaves the database unchanged. Load all pages into the file and leave out `next_token`.

An account that was in an earlier full list and is missing from a later one is stored with that relationship turned off.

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

`--kind` is `like`, `repost`, `quote`, or `reply`. The command prints one JSON summary. It does not change the JSON file. Running it again on the same file keeps the same row counts. A page does not remove rows that are absent from that file. Each reply and each quote keeps its own post id, so two from the same account on one post are two rows. Likes and reposts stay one row per account per post.

A plain repost is stored with `is_repost` 1 and `reference_type` none. The owner's reply is `reference_type` reply, and the owner's quote is `reference_type` quote. A post with no reply and no quote is `reference_type` none. A null `reference_type` means that row has not been loaded since the column was added. Load the saved posts page again to fill it. A post absent from that page stays null. An engagement page whose post is not already in the store is refused, and no engagement row is written.

`skills/ingest-posts/SKILL.md` says when a bot should run the tool and what the JSON means.

## Score neighbours

```bash
python tools/score_neighbours.py --db xtend.db --since 2026-01-01T00:00:00Z --until 2026-01-08T00:00:00Z
```

The command reads the database and does not change it. It prints one JSON object with two lists. `standalone_originals` ranks accounts that engaged with posts whose `reference_type` is none. `non_reposts` ranks accounts that engaged with every post where `is_repost` is 0. Both lists use the same weights and the same reply cap. A plain repost is in neither list. At most 3 distinct replies from one account on one post count. Default weights are X's home-mixer probability coefficients (like 0.708, repost 1.0, quote 5.0, and reply 5.0), reused as a local heuristic. They multiply a predicted probability in the ranker, not a count of engagements.

`unknown_posts` counts in-window posts with `is_repost` 0 whose `reference_type` is null. When the column is missing, every in-window non-repost is unknown. Unknown posts are left out of `standalone_originals` and included in `non_reposts`.

For You drops replies and reposts from authors the viewer does not follow (`EnablePhoenixOonReplies` is false). Quotes are not removed by that filter. The drop is pinned to x-algorithm `e19d150d`, [home-mixer/filters/oon_retweet_reply_filter.rs](https://github.com/xai-org/x-algorithm/blob/e19d150d054046b0df526ebd21ac50d818167626/home-mixer/filters/oon_retweet_reply_filter.rs#L15-L28) lines 15-28 and [home-mixer/params/param.rs](https://github.com/xai-org/x-algorithm/blob/e19d150d054046b0df526ebd21ac50d818167626/home-mixer/params/param.rs#L74-L83) lines 74-83. Out-of-network candidates that get through are multiplied by `OonWeightFactor` 0.75, pinned to [vm-ranker/params.rs](https://github.com/xai-org/x-algorithm/blob/e19d150d054046b0df526ebd21ac50d818167626/vm-ranker/params.rs#L260-L263) lines 260-263 and [xai-value-model/scoring.rs](https://github.com/xai-org/x-algorithm/blob/e19d150d054046b0df526ebd21ac50d818167626/xai-value-model/scoring.rs#L336-L344) lines 336-344. A reply or repost from an account the viewer follows is also multiplied by 0.75, while an in-network original or quote is not (`EnableOonRescoreForInNetworkRepliesRetweets` is true, [vm-ranker/params.rs](https://github.com/xai-org/x-algorithm/blob/e19d150d054046b0df526ebd21ac50d818167626/vm-ranker/params.rs#L236-L239) lines 236-239). The neighbour sum does not apply that factor.

`skills/score-neighbours/SKILL.md` says when a bot should run the tool.

## Check the database

```bash
python tools/db_lint.py --db xtend.db
```

The command reads the SQLite file and `schema.sql`. It prints one line per problem and does not change the file. Exit code 0 means the checks are clean.

`skills/db-lint/SKILL.md` says when a bot should run the tool.

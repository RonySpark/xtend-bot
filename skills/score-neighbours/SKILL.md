# score_neighbours

Use this when the shared SQLite store should be ranked by who engaged with the owner's posts. The tool prints two lists. Do not use it to load posts or to call X. The database is not changed.

Input:

    python tools/score_neighbours.py --db DB --since UTC --until UTC [--like-weight N] [--repost-weight N] [--quote-weight N] [--reply-weight N]

`--since` is inclusive and `--until` is exclusive. Both are ISO 8601 UTC. The window is the post's `created_at`. Default weights are X's home-mixer probability coefficients (like 0.708, repost 1.0, quote 5.0, and reply 5.0), reused as a local heuristic. In the ranker those coefficients multiply a predicted probability, not a count of engagements. A printed score is rounded to 3 decimals. Rank uses the exact sum.

`standalone_originals` ranks engagement on posts whose `reference_type` is `none`. `non_reposts` ranks engagement on every post with `is_repost` 0. Both lists use the same weights and the same reply cap. A plain repost (`is_repost` 1) is in neither list. The post's author does not score on their own post. Likes and reposts count once per account per post. Each distinct quote counts. Distinct replies from one account on one post count up to 3. Score is likes times like weight, plus reposts times repost weight, plus quotes times quote weight, plus counted replies times reply weight. X's +15 mutual-follow reply boost applies only to original posts, never to reply counts. It is pinned to x-algorithm `52d45989` in [home-mixer/params/param.rs](https://github.com/xai-org/x-algorithm/blob/52d45989090e63992ba04e4f6cfccd73bf8cc05c/home-mixer/params/param.rs#L472-L478) lines 472-478 and [xai-value-model/weights.rs](https://github.com/xai-org/x-algorithm/blob/52d45989090e63992ba04e4f6cfccd73bf8cc05c/xai-value-model/weights.rs#L127-L134) lines 127-134.

For You drops replies and reposts from authors the viewer does not follow (`EnablePhoenixOonReplies` is false). Out-of-network candidates that get through are multiplied by `OonWeightFactor` 0.75. Quotes are not removed by that filter. The pin is x-algorithm `52d45989`, [home-mixer/filters/oon_retweet_reply_filter.rs](https://github.com/xai-org/x-algorithm/blob/52d45989090e63992ba04e4f6cfccd73bf8cc05c/home-mixer/filters/oon_retweet_reply_filter.rs#L15-L28) lines 15-28 and [home-mixer/params/param.rs](https://github.com/xai-org/x-algorithm/blob/52d45989090e63992ba04e4f6cfccd73bf8cc05c/home-mixer/params/param.rs#L74-L84) lines 74-84. The neighbour sum does not apply that factor.

`unknown_posts` counts in-window posts with `is_repost` 0 whose `reference_type` is null. When the database has no `reference_type` column, every in-window non-repost is unknown. Unknown posts are left out of `standalone_originals` and included in `non_reposts`.

Output is one JSON object: `since`, `until`, `weights`, `reply_cap`, `unknown_posts`, `standalone_originals`, and `non_reposts`. Each row in either list has `rank`, `x_user_id`, `handle`, `score`, `likes`, `reposts`, `quotes`, and `replies`. `replies` is the counted number after the cap. Highest score is first. Equal scores put the larger reply-plus-quote count first, then the smaller `x_user_id`. Exit code 0 means success.

# unfollow_candidates

Use this when the shared SQLite store should be ranked into unfollow-candidate rounds. The tool prints markdown. Do not use it to unfollow, follow, mute, post, message, or call X. The database is not changed.

Input:

    python tools/unfollow_candidates.py --db DB --config CONFIG [--as-of YYYY-MM-DD]

`CONFIG` is a local JSON file. Copy `config.example.json` and keep the real file out of git. It holds `protected_list_ids`, `dormant_list_id`, `never_suggest`, `big_account_followers`, `daily_cap`, and `round_size`. The cap and the round size are read from that file.

Candidates are accounts with `i_follow` 1. Silence uses whole UTC days since `last_post_at`: `2y+` is 730 or more, `1-2y` is 365 through 729, and `6-12m` is 182 through 364. A newer post, or a missing date, is not silence. Order is `2y+`, then `1-2y`, then `6-12m`, oldest silence first. Equal dates put the smaller `x_user_id` first.

Accounts with `follows_me` 0 that are not silent are a separate group after the silence buckets. They do not share a round with silence. A null `follows_me` is unknown and is not that group. Members of `dormant_list_id` are not protected. They are tagged `dormant`. If they are not already in a silence or no-follow-back group, they are listed after those groups.

Never printed: a member of any `protected_list_ids` entry, an account whose `followers_count` is at least `big_account_followers`, an account with `i_muted` or `i_blocked` set, and a handle in `never_suggest` (compared without case). A missing `followers_count` is flagged `unknown_followers`, shown, and left out of the rounds. If a `protected_list_ids` or `dormant_list_id` value has no membership rows, the command exits 1 and names the import to run.

A bio whose `description` contains Tesla, SpaceX, or xAI as a word, any case, is flagged `needs_look`. That row is shown under "Needs your look" and is not placed in a round. It does not use a slot in `daily_cap`. `extra_hold_flags` is the place a later manual keep mark, such as `keep:founder`, can do the same. This tool does not write keep marks and has no UI for them.

Each row shows the handle, `https://x.com/` profile link, bucket, last post date, followers, follows-back, and flags. Exit code 0 means success. A `last_post_at` that is not a calendar date or an ISO 8601 UTC timestamp exits 1 and names the account.

# load_last_posts

Use this when followed accounts need a `last_post_at` taken from a local file or from posts already in the store. Do not use it to call X. There is no timeline client in this repo.

Input:

    python tools/load_last_posts.py --db DB [--file FILE] --limit N [--date YYYY-MM-DD] [--fresh-days N]

`FILE` is not modified. It is a JSON object with a `data` array (`id` or `username`, optional `last_post_at`, optional `description`) or a CSV with `last_post_at` and `x_user_id` or `handle`. A timestamp must be ISO 8601 UTC or `YYYY-MM-DD`. A bad value exits 1 before the database is opened.

The command checks accounts with `i_follow` 1. It skips a row whose `last_post_checked_at` is newer than `--fresh-days` (default 7). `--limit` is how many stale rows this run stores, smallest `x_user_id` first among rows that have not been checked, then the oldest check. The next run continues with the rest, so a full refresh can spread across days. A date in the file wins. If the file has no date, the newest valid `posts.created_at` for that account is stored. If neither has a date, the stored `last_post_at` is left as it is and the row is still marked checked. A `description` in the file is stored. Accounts the owner does not follow are left unchanged.

Output is one JSON object: `date`, `limit`, `fresh_days`, `checked`, `skipped_fresh`, `remaining`, and `with_last_post`. Exit code 0 means success.

# import_liking_users

Use this when saved X API v2 liking_users pages for the owner's posts should update the shared SQLite store. Do not use it to call X. Do not use aggregate like totals.

Input:

    python tools/import_liking_users.py --db DB --dir DIR [--out DIR] [--date YYYY-MM-DD]

`DIR` holds one liking_users page per file. Name the first page `{x_post_id}.json`. Name later pages `{x_post_id}.page2.json`, `{x_post_id}.page3.json`, and so on. Each file is a raw `GET /2/tweets/:id/liking_users` response: a `data` array of users (`id`, `username`). The date defaults to today, UTC, and is stored on accounts as `first_seen` and `last_seen`.

Each post must already be in the store. A page with `meta.next_token` needs the next page file. A missing page, a file name with no post id, a malformed user, or a post that is not in the store exits 1 and leaves the store unchanged. A file of aggregate like totals, with a count per account and no post id, is refused. The tool does not invent a post id and does not turn a count into likes.

`--out` writes one combined liking_users page per post, with no `next_token`, in the shape `ingest_posts.py --kind like` already accepts. Input files are not modified. Running the same directory again keeps the same row counts. A page does not remove likes that are absent from that directory.

Output is one JSON object: `snapshot_date`, `posts`, `pages`, `likes`, `engagements`, and `accounts`. `posts` is how many posts were imported. `pages` is how many input files were read. `likes` is how many liker rows this run upserted. `engagements` and `accounts` are table row counts. Exit code 0 means success.

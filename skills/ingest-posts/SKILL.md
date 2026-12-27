# ingest_posts

Use this when saved raw X API v2 pages of the account owner's posts, and of likes, reposts, quotes, and replies on those posts, should update the shared SQLite store. Do not use it to call X.

Input:

    python tools/ingest_posts.py --db DB --file FILE --kind posts --owner X_USER_ID [--date YYYY-MM-DD]
    python tools/ingest_posts.py --db DB --file FILE --kind like|repost|quote|reply --post X_POST_ID [--date YYYY-MM-DD]

`FILE` is not modified. `--kind posts` reads one user-posts page: a `data` array of posts (`id`, `text`, `author_id`, `created_at`, `referenced_tweets`) and `includes.users` for `--owner`. `--kind like` reads one liking_users page for `--post` (`id`, `username`). `--kind repost` reads a user page (`id`, `username`). `--kind quote` reads a post page whose authors are in `includes.users` and whose `referenced_tweets` point at `--post` with type `quoted`. `--kind reply` reads a post page whose authors are in `includes.users`. A reply is kept when its `referenced_tweets` point at `--post` with type `replied_to`, or when it is a reply whose `conversation_id` is `--post`. A nested reply in that conversation is stored on the root post. A reply with no `conversation_id` still needs a direct `replied_to` reference to `--post`. The date defaults to today, UTC, and is stored on accounts as `first_seen` and `last_seen`. A like page that carries aggregate like totals is refused.

A plain repost is a post with `referenced_tweets` type `retweeted`. It is stored on the owner's account with `is_repost` 1 and `reference_type` none. `score_neighbours` leaves that post out of both lists. The owner's reply is stored with `is_repost` 0 and `reference_type` reply. The owner's quote is stored with `is_repost` 0 and `reference_type` quote. A post with both `replied_to` and `quoted` is stored as reply. A post with no reply and no quote is stored as `reference_type` none. The referenced post itself is not stored. Each quote and each reply is its own engagement row. `source_post_id` is that quote or reply's post id, so two replies from one account on one post are two rows. A nested reply keeps its own post id in `source_post_id`. Likes and reposts leave `source_post_id` empty and stay one row per account per post.

A null `reference_type` means the row was stored before the column existed. Run this command again on the saved posts page to fill those rows. A post that is absent from that page stays null.

An engagement whose post is not already in the store is refused. The command exits 1, prints `post not in store: X_POST_ID`, and writes no engagement row.

Output is one JSON object. For posts: `snapshot_date`, `kind`, `upserted`, `reposts`, `posts`, and `accounts`. For an engagement: `snapshot_date`, `kind`, `x_post_id`, `upserted`, `engagements`, and `accounts`. `posts`, `engagements`, and `accounts` are table row counts. `reposts` counts plain reposts in this file. Exit code 0 means success.

The same file does not add rows. A page does not delete posts or engagements that are absent from the file. Accounts already in the store keep `follows_me` and `i_follow`. A page that omits `verified` leaves an existing account's `verified` unchanged. A new account from that page is stored with `verified` 0. A page that sets `verified` to true or false updates the stored value. A missing username is refused, so `handle` is always taken from the page.

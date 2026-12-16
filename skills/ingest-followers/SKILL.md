# ingest_followers

Use this when a saved raw X API v2 followers, following, mute, or block file should update the shared SQLite store. Do not use it to call X.

Input:

    python tools/ingest_followers.py --db DB --file FILE --list followers|following|muted|blocked|protected|dormant [--list-id ID] [--date YYYY-MM-DD]

`FILE` is not modified. It is a JSON object with a `data` array of users (`id`, `username`, `public_metrics`). `--list followers` turns on `follows_me`. `--list following` turns on `i_follow`. `--list muted` turns on `i_muted` for accounts the owner has muted. `--list blocked` turns on `i_blocked` for accounts the owner has blocked. The tool does not record who muted or blocked the owner. `--list protected` and `--list dormant` require `--list-id` and store membership for that id only. They do not change follow, mute, or block flags. A later import of one list id does not remove members of a different id. A `description` string on a user is stored. A file that omits `description` leaves the stored bio. The date defaults to today, UTC. A file with `meta.next_token` is one page, not the full list. The tool exits with an error and does not change the store. Load all pages into one file that has no `next_token`. That file is the full list for the relationship.

Output is one JSON object: `snapshot_date`, `list`, `upserted`, `cleared`, `accounts`, and `snapshots`. Protected and dormant summaries also include `list_id`. `accounts` and `snapshots` are table row counts. Exit code 0 means success.

The same file and date do not add rows. An account missing from a later full followers, following, mute, or block list is saved with that relationship set to 0, plus a snapshot row for the new date. An account missing from a later protected or dormant file is removed from that list id only. A snapshot row stores `follows_me` and `i_follow`. Mute and block stay on the account.

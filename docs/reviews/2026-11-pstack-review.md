# November 2026 pstack review

Reviewed `dcaf70a0f8d111022ac3d46d8c28bb74ad4f67cc` on `main`. Every finding below was run against that commit. Rank is user impact, then likelihood, then how small the fix is.

The premise under the boolean bugs is "a missing flag is the same as false." Counts do not follow it. A missing `followers_count` stays null, and an explicit 0 stays 0. `reference_type` null stays out of `standalone_originals` and increments `unknown_posts`. `verified`, `follows_me`, and `i_follow` do not.

## Security

No real X handle, follower payload, or secret is in the tree or in `git log --all -p`.

Every non-empty `username`, `name`, and `description` in `tests/fixtures` and in that history casefolds to a `sample` or `synthetic` prefix. `dcaf70a` does not touch the fixtures. A secret-shaped regex matched only the identifier `tokens` in `tools/db_lint.py`, the fixture key `next_token`, and the CI step name that says it scans for secrets. Those are not credentials. The gitleaks binary from `.github/workflows/ci.yml` was not run here. CI pins gitleaks 8.30.1 with a checksum.

## Where the tools meet

Four command line tools share one SQLite file defined by `schema.sql`. `tools/ingest_followers.py` replaces one follow flag from a file it treats as the full list. `tools/ingest_posts.py` upserts posts and engagements and does not delete rows the file omits. `tools/score_neighbours.py` reads only. `tools/db_lint.py` reads `schema.sql` and the file. Both ingest tools call `apply_schema`, which runs `schema.sql` and, if `posts.reference_type` is missing, adds that column.

## Ranked fixes

### 1. Refuse an incomplete follower file

**Evidence.** `tools/ingest_followers.py` lines 186-202 set the active flag to 0 for every account missing from the file. `skills/ingest-followers/SKILL.md` line 9 says to treat the array as the full list. `README.md` tells you to save a raw API response, and those responses are pages. A file whose `meta.next_token` is set, after a three-account followers load, exits 0 with `cleared` 2. Account `1001` stays `follows_me` 1. Accounts `1002` and `1003` become 0. A file whose `meta.result_count` is 1000 and whose `data` has one user also exits 0 with `cleared` 2. A file that is only `{"meta": {"result_count": 0}}` clears all three. That last case is what an empty full list should do. The first two are not full lists.

**Why it matters.** One page turns people who still follow you into people who do not. The new snapshot stores that absence.

**Smallest fix.** Exit 1 before any write when `meta.next_token` is present, or when `meta.result_count` is present and is not the length of `data`. Keep the clear for a file that passes that check, including a real empty list. Add a test that a page with `next_token` leaves the previous rows unchanged.

**Size.** S. **Tag.** engineering.

### 2. Keep unknown verified unknown

**Evidence.** `schema.sql` line 9 allows null. `verified INTEGER DEFAULT 0` still fills an omitted column with 0. An insert of null passes `db_lint.py` with no output. `tools/ingest_followers.py` line 43 stores 0 when `verified` is missing, null, false, or any value other than JSON true. The string `"true"` is stored as 0. Lines 124-127 then assign `verified = excluded.verified` on conflict, with no `COALESCE`. A row stored as verified 1, loaded again from a page that omits `verified`, is stored as 0. `followers_count` on that same row updates from 4 to 9, which is the real new count. `db_lint.py` on that file exits 0. `tools/ingest_posts.py` lines 246-252 do use `COALESCE` for an existing row, then force 0 when the account is new. `skills/ingest-posts/SKILL.md` line 20 says that new account is stored with verified 0. `tests/test_ingest_posts.py` lines 252-253 require account `1006` to be 0.

**Why it matters.** Unknown and "the API said not verified" become the same bit. A later follower file that does not request the field erases a known true value, and lint calls the file clean.

**Smallest fix.** Store null when the key is missing or null. Reject a value that is not a JSON boolean. On conflict, keep the stored value when the new value is null. Drop `DEFAULT 0`. Change the skill sentence and the assertion on account `1006` so they expect null. Do this in one change so the test cannot keep the bug.

**Size.** S. **Tag.** engineering.

### 3. Keep unknown follow flags unknown

**Evidence.** `schema.sql` lines 6-7 declare `follows_me` and `i_follow` `NOT NULL DEFAULT 0`. `tools/ingest_posts.py` line 259 inserts 0 and 0 for a new account. A like for account `601` with no follow fields and no `verified` exits 0 and stores `verified` 0, `follows_me` 0, `i_follow` 0, and `followers_count` null. A followers load of `followers_day1.json` on 2026-01-01 stores `follows_me` 1 and `i_follow` 0 for accounts `1001`, `1002`, and `1003`, and each snapshot copies that `i_follow` 0. That file never loaded following. A later following file that contains only `1002` exits 0 with `cleared` 0 and 4 snapshots. Account `1002` becomes `i_follow` 1 and gets a 2026-01-03 snapshot. Accounts `1001` and `1003` stay `i_follow` 0 and get no new snapshot. The clear at `tools/ingest_followers.py` lines 186-202 only updates rows whose flag is already 1. `tests/test_ingest_followers.py` lines 95 and 130 require that unloaded flag to be 0. `tests/test_ingest_posts.py` lines 221-223 require the owner loaded only from a posts page to have both flags 0.

**Why it matters.** A flag this file did not load is stored as "does not follow," and the snapshot copies it. Someone who only liked a post looks the same as someone a full list proved does not follow you.

**Smallest fix.** Allow null in both columns and drop the defaults. Insert null for a flag the current file did not load, including the followers insert and the post insert, and let the snapshot store that null. When a follower file passes the check in item 1, set that flag to 0 for every account not in the file, including nulls, and write those snapshots. Change the three assertions above so an unloaded flag is null and a loaded false stays 0. One job, because the clear is wrong until null exists, and null is wrong until the clear covers it.

**Size.** M. **Tag.** engineering.

### 4. Do not drop a post whose timestamp will not parse

**Evidence.** `tools/score_neighbours.py` lines 39-50 catch `ValueError` and return false. Lines 75-80 count `unknown_posts` only after that check. `skills/db-lint/SKILL.md` accepts a calendar date on every `*_at` column. A post with `created_at` `2026-01-03`, `reference_type` `none`, and one like makes `db_lint.py` exit 0. `score_neighbours.py` also exits 0, with `unknown_posts` 0, `standalone_originals` empty, and `non_reposts` empty. The same command on `created_at` `not-a-date` exits 0 with an empty rank while lint exits 1. Post ingest itself rejects a date-only `created_at` with exit 1 and `data[0].created_at must be an ISO 8601 UTC timestamp`.

**Why it matters.** A post lint calls valid disappears from both ranks, and the new unknown counter does not mention it. The rank looks complete.

**Smallest fix.** Let the parse error leave `score`. Exit 1 and name the post id. Do not decide in this job whether a calendar date should mean UTC midnight. That is a separate product call. The job is to stop a success that hid the row.

**Size.** S. **Tag.** engineering.

### 5. Reject a bad last_post_at at ingest

**Evidence.** `tools/ingest_followers.py` lines 37-39 accept any string. A follower object with `last_post_at` `yesterday` ingests with exit 0. `db_lint.py` then exits 1 and prints `bad timestamp: accounts.last_post_at row 1 value 'yesterday'`. Post `created_at` is already checked. This field is not.

**Why it matters.** The load looks successful and the next check fails. The bad string is already stored, and a later file that omits `last_post_at` keeps it through `COALESCE`.

**Smallest fix.** Use the same UTC check as post `created_at` for `last_post_at` in both ingest tools. Reject the file before the write.

**Size.** S. **Tag.** engineering.

### 6. Treat an unrecognized reference type as unknown

**Evidence.** `tools/ingest_posts.py` lines 137-142 set `reference_type` to `none` unless the references include `replied_to` or `quoted`. A posts page whose first post has `referenced_tweets` type `other` exits 0 and stores that post as `is_repost` 0 and `reference_type` `none`. `tools/score_neighbours.py` lines 82-83 put every `none` into `standalone_originals`. Null is the only unknown state, and this path never writes null for a post it just read. A missing `referenced_tweets` array is a real original and should stay `none`.

**Why it matters.** A type the parser does not know becomes a standalone original. Engagement on it is ranked as if the post had no reference.

**Smallest fix.** If any reference type is not `retweeted`, `replied_to`, or `quoted`, exit 1 and name the post. Do not store `none` for that row.

**Size.** S. **Tag.** engineering.

### 7. Make a missing column a clean error

**Evidence.** `tools/ingest_followers.py` lines 82-93 run `schema.sql` and add only `posts.reference_type`. `README.md` lines 7-9 describe that one column. An old `posts` row kept `reference_type` null, and score then reported `unknown_posts` 1, an empty `standalone_originals`, and the liker on `non_reposts`. That part matches the skill. The same run against an `accounts` table that has no `last_post_at` still exits 1 with a traceback ending in `sqlite3.OperationalError: table accounts has no column named last_post_at`. After the crash, `posts.reference_type` is already present and `accounts.last_post_at` is not. A database built from `schema.sql` at `8bc1e6d` has `verified INTEGER NOT NULL DEFAULT 0`. Current ingest leaves that `NOT NULL` in place, stores a missing verified as 0, and `UPDATE accounts SET verified = NULL` raises `IntegrityError`. `db_lint.py` on that file exits 0. A database built from `6ee3ac3`, whose `engagements` table has no `source_post_id`, makes posts ingest exit 1 with `sqlite3.OperationalError: no such column: source_post_id` while creating the partial unique index. The column is still absent.

**Why it matters.** The next column repeats the crash, and the crash happens after a partial schema change. An old file also keeps `verified` `NOT NULL`, so the null fix in item 2 cannot be stored, and lint still exits 0.

**Smallest fix.** Before any insert, compare `schema.sql` columns and their `NOT NULL` with `PRAGMA table_info`. Add a missing nullable column the way `reference_type` is added, or exit 1 with one line that names the missing column or the extra `NOT NULL`. Do not add a migration framework. Delete the one-off `ALTER` once the general check exists.

**Size.** M. **Tag.** engineering.

### 8. Delete the second user parser

**Evidence.** `as_count`, user parsing, `connect`, and the date flag exist in both `tools/ingest_followers.py` and `tools/ingest_posts.py`. They already disagree. Follower ingest writes verified 0 for a missing key and overwrites on conflict (`tools/ingest_followers.py` lines 43 and 124). Post ingest keeps an existing verified value (`tools/ingest_posts.py` lines 246-262). No function in the four tools is uncalled. The waste is the second copy.

**Why it matters.** Item 2 can be fixed twice and drift again on the next field. The copy is how verified and the follow flags got different null behavior from the counts.

**Smallest fix.** After items 2 and 3, keep one parser and one `apply_schema`, and delete the other. Do not add a third wrapper.

**Size.** M. **Tag.** engineering.

### 9. Sort tied ids as integers

**Evidence.** `skills/score-neighbours/SKILL.md` line 17 says the smaller `x_user_id` wins a tie. `tools/score_neighbours.py` line 167 sorts the text. Two accounts with one like each, ids `9` and `10`, come out `10` then `9` on `standalone_originals`. The ranking test uses ids of equal length, so it passes for both orders.

**Why it matters.** Snowflake ids change length. Equal scores then rank a numerically larger id first.

**Smallest fix.** Sort the tie by the integer value of `x_user_id`. Add a two-row test with lengths that differ.

**Size.** S. **Tag.** engineering.

### 10. Decide whether one database is one creator

**Evidence.** `score_sets` reads every non-repost in the window. There is no owner argument. A database whose only in-window post belongs to account `2000`, with a like from account `1001`, exits 0 and ranks `1001` on `standalone_originals`. The skill says "the owner's posts."

**Why it matters.** A second `--owner` load mixes two creators into one rank. Nothing in the tool tells you that happened.

**Smallest fix.** This needs a product call. If one file is one creator, exit 1 when the posts in the window have more than one `account_id`. If one file may hold several creators, add `--owner` and rank only that account. Do not do both.

**Size.** S. **Tag.** product-decision.

### 11. Make lint fail when a declared constraint is gone

**Evidence.** `tools/db_lint.py` `check_schema` lines 160-170 look for table and column names. They do not read `CHECK` text or index names. A database whose `verified` check was removed, with `verified` set to 2, and whose engagement unique indexes were dropped, makes `db_lint.py` exit 0 with no output.

**Why it matters.** Lint is the check CI runs on a built database. A file that no longer has the constraints still looks clean, including a verified value the schema forbids.

**Smallest fix.** Compare index names and `CHECK` fragments from `schema.sql` with `sqlite_master`. Fail when one is missing. One job. Do not also re-implement every data check.

**Size.** M. **Tag.** engineering.

### 12. Reject a like or repost that carries a source post id

**Evidence.** `schema.sql` lines 44-50 unique a like with a null source separately from a like with a source. Two like rows for one account and one post, with source ids `1` and `2`, make `db_lint.py` exit 0. Score then reports `likes` 2 and score `1.416`, which is `2 * 0.708`. Ingest writes null sources for likes and reposts, so the current CLI does not create this. The schema and the ranker still accept it. The skill says a like is one row per account per post.

**Why it matters.** A hand edit or a later writer inflates the rank, and lint agrees.

**Smallest fix.** Add one `CHECK` that a like or repost has a null source, and a quote or reply has a source. Score already skips a quote or reply with a null source. The check makes that row unloadable instead of invisible.

**Size.** S. **Tag.** engineering.

### 13. Delete tests that pin column order and skill sentences

**Evidence.** `tests/test_ingest_followers.py` lines 67-80 require the `accounts` column list in order. Reordering or appending a column fails the test when the ingest result is unchanged. `tests/test_score_neighbours.py` lines 195-198 and 340-349 require exact skill phrases, including `probability coefficients` and the `unknown_posts` sentences. `tests/test_ingest_posts.py` `test_skill_stores_reference_type` does the same for the post skill. Rewording the skill fails those tests when the rank is unchanged. The assertion that account `1006` is verified 0 is the opposite problem. It locks the wrong result. Item 2 changes it. Item 3 changes the assertions that require an unloaded follow flag to be 0. The rank tests build rows with SQL, so they stay green if ingest writes the wrong `reference_type`.

**Why it matters.** The next schema or copy edit fails tests that do not protect a user-visible result, and the ingest-to-score path has no test of its own.

**Smallest fix.** Delete the column-order asserts and the skill-phrase asserts. Keep the rank, mutual-follow, and unknown-post behavior tests. Add one test that loads the fixture pages through the ingest commands and checks `unknown_posts`, `standalone_originals`, and `non_reposts`.

**Size.** S. **Tag.** engineering.

### 14. Reject a non-finite weight, and do not print a positive score as 0

**Evidence.** `--like-weight nan` exits 0 and the JSON contains `NaN`. `--like-weight 0.0004` on one like prints `score` `0.0` with `likes` 1, because `tools/score_neighbours.py` line 153 keeps any sum that is not `<= 0` and line 175 rounds to 3 decimals. Default weights do not round a single like to 0. The like weight 0.708 stays 0.708.

**Why it matters.** A caller can ship a rank whose score is not a number, or a rank that shows 0 for a real like.

**Smallest fix.** Exit 1 unless every weight is finite. Round for display only, and if the exact sum is positive and the rounded value is 0, print the exact sum. One change in `rank_posts`.

**Size.** S. **Tag.** engineering.

### 15. Pin pytest, and do not let the happy-path lint stand in for the bugs above

**Evidence.** `.github/workflows/ci.yml` lines 4-6 run on `push` and on `pull_request`, so a branch push inside a pull request runs the workflow twice. Line 20 installs pytest with no version. This machine resolved pytest 9.2.0. The `db-lint` job loads the fixture pages and expects exit 0. That path passes. It does not load a partial follower page, a missing `verified`, or a date-only `created_at`. `python3 -m pytest -q` on this commit prints `33 passed in 2.21s` under Python 3.12.3. Those tests include the fixture lint and still miss the probes in items 1 through 6.

**Why it matters.** CI exits 0 on the bugs with the highest user impact. An unpinned pytest can also fail the build on a release the tests never saw.

**Smallest fix.** Pin pytest in a lock or a requirements file and install that file in both jobs. Add `concurrency` so a new push cancels the previous run. The behavior tests belong in items 1 through 6, not in a second lint script.

**Size.** S. **Tag.** engineering.

## Tests

```text
python3 -m pytest -q
.................................                                        [100%]
33 passed in 2.21s
```

Python 3.12.3. pytest 9.2.0.

## Cleared

These were run and match the written behavior.

- A missing `followers_count` stays null. An explicit `followers_count` of 0 and `following_count` of 0 stay 0. Account `502` showed that split in the verified probe.
- The same account loaded as followers and then as following ends with both flags 1, and the snapshot for that date stores both flags.
- A second likes page does not delete the liker from the first page.
- A post whose `created_at` equals `--since` is included. `--until` stays exclusive in the existing rank test.
- Null `reference_type` increments `unknown_posts`, stays off `standalone_originals`, and stays on `non_reposts`.
- Post ingest rejects a date-only `created_at` before a write.
- Both follow flags can be loaded for one account without clearing the other flag.
- No function under `tools/` or `tests/` is uncalled.

## Method

The review is read-only apart from this file. Named adversary models were rejected by the runner, so the extra passes used Grok on worktrees of the parent commit. One of those passes was re-run on `dcaf70a`. The unloaded follow flag, the `8bc1e6d` `verified` `NOT NULL`, and the `6ee3ac3` missing `source_post_id` crash are folded into items 3 and 7. The other passes were not used. The commands in the items above were run on `dcaf70a`.

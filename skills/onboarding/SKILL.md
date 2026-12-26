# onboarding

Use this when a person is setting up xtend-bot for the first time, or when a saved `onboarding_state.json` shows setup is unfinished. Stay read-only on X until the person approves a later routine. Do not unfollow, follow, mute, post, or message.

## Contract

Read-only first. Nothing changes on X without approval. Progress auto-saves in `onboarding_state.json`.

## Recovery

Run `python3 tools/propose_config.py status --state onboarding_state.json` before you ask a new question.

- If `incomplete` is true, offer Resume or Restart. Resume continues at `next_stage`. Restart deletes local `onboarding_state.json` and `config.draft.json` only after the person asks.
- If a step fails, say what failed in one line, say the next action, and keep the saved stage. Do not start over.
- If `propose` exits 1 and stderr mentions `next_token`, the saved file is one page. Load every page into one file with no `next_token`, then rerun `propose`. Existing `config.draft.json` and `onboarding_state.json` stay unchanged.

## Stage 0. preflight

Say the two-line contract. Check that the X connector can read. If `xtend.db` exists, run `python3 tools/db_lint.py --db xtend.db`. If lint fails, stop and name the first problem. If the database is missing, say that later ingest will create it.

## Stage 1. goal_capture

Ask one question: is the goal cleanup, grow mutuals, or a cautious mix of both? Save the answer as `--goal cleanup|grow_mutuals|both_cautious`.

## Stage 2. audit_lists

Save the full following list and the owned or followed lists as JSON. Then run:

    python3 tools/propose_config.py propose --following following.json --lists lists.json --state onboarding_state.json --out-draft config.draft.json --goal GOAL

This command reads files and writes a draft. It does not call X. Show the JSON rationale in plain language.

## Stage 3. review_config

Show one defaults card: keep lists, dormant list, `big_account_followers`, `daily_cap` 10, `round_size` 5, proposed `needs_look` words, and empty `never_suggest`. Ask one optional question: anything you are nervous about touching? Map answers into `never_suggest` or `needs_look_*` in the draft. After the person accepts, run:

    python3 tools/propose_config.py commit --draft config.draft.json --out config.json --state onboarding_state.json

If commit exits 1, leave `config.json` unchanged and fix the named field.

## Stage 4. dry_run

Preview value with read-only commands. Build a stranger-audit prompt with `python3 tools/stranger_audit.py build`. Rank neighbours with `python3 tools/score_neighbours.py`. Print unfollow rounds with `python3 tools/unfollow_candidates.py`. Show a few candidates and a few held accounts with reasons. Do not enable a routine.

## Stage 5. activate

Ask for an explicit yes before any recurring run. Never turn a routine on by default. Keep the Day-1 cap at 10. Offer a later step to 20, then 50, then 100 only after the person agrees with recent rounds. After the first real preview, you may ask one optional line: what felt slow or unclear?

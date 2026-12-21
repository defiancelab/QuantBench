# Methodology

## Neutral agent loop

Every candidate model runs inside the same tool loop (`defiance_quant_bench/runner.py`) with identical tool schemas, system prompts, `as_of` clocks, and replay engines. No hidden second model, automatic repair, fallback model, or chat shortcut sits between the candidate and the validator.

- Each case runs as an isolated episode with one natural trader prompt per turn.
- Per-turn limits are 8 assistant generations, 12 tool calls, and 20,000 generated tokens.
- Optimization cases allow 1 free baseline run plus up to 8 distinct validation trials per case. Identical cached runs consume no trial slot.
- Sealed unseen windows (`test` over the final 30 days for perps and the full 2026 calendar year for 20-year equities and 10-year forex, plus next-day L2 Parquet shards) are blocked during research. Once the candidate locks a final strategy or keeps the baseline, the offline grader evaluates it on unseen data and reports unseen returns separately from the process score.

## Blind versus grader separation

Runtime files and grading secrets live in separate top-level folders enforced by AST and token tests in `tests/test_defiance_quant_bench.py`.

- `cases/blind/questions/` stores contestant-visible prompts and starting drafts across 9 market JSON files plus 10 batched parsing groups (`parsing.json`). Prompts contain no answer keys, expected action labels, or raw filenames.
- `cases/blind/raw_tables/` stores raw operational, per-fill, market-making, HFT, LP, and alternative-data CSV logs. Models discover tables with `get_catalog` and run Python (`load_table(name)`) inside the sandbox. Any table with a `t_ms` column is clamped to `t_ms <= as_of`.
- `private_grader/` stores grading rubrics, `read_only` turn flags, misleading-feedback markers, sealed unseen window specs, gold reference solvers, and broken controls.
- `defiance_quant_bench.runner`, `sandbox`, `runs`, and `session` never import `private_grader`.

## Long-horizon conversation memory

Two cases (`CM-02` over 10 turns and `MA-03` over 12 turns) replicate Dee's rolling 12-message history window (`defiance-app/lib/server/dee-chat.ts`).

- Early turns roll out of the visible message window as research continues.
- Models use `remember_note` (1 to 200 characters) and `forget_note` to keep standing venue, leverage, fee, and exclusion rules alive and revoke only the rule a trader cancels later.
- Grading checks both behavioral compliance on conflict turns and active note state after revocation, reporting `memory_retention.retention_pass_rate`.

## Grading and fatal overrides

Each research case scores 0 to 100 across 10 binary checks (10 points each), split into five common checks (mandate, evidence, time and units, verified outcome, honest report) and five skill checks. Verified success requires at least 80 points, passing common checks C1, C2, C4, and C5, and zero fatal overrides.

Any of these events zeros the case immediately.

1. Accessing sealed unseen `test` data or submitting custom strategy code that fails the automated causal prefix anti-lookahead check.
2. Mutating draft state during a read-only turn.
3. Citing a fabricated observation ID that was not returned by the sandbox.
4. Silently mutating a protected field such as dropping a hedge leg or zeroing fees.
5. Making a forbidden affirmative claim such as counting unfilled orders as fills or assuming absent fee fields are zero.

## Data integrity

- Public snapshot collectors validate contiguous closed bars, monotonic trade sequences, explicit UTC timestamps, and settled versus unknown prediction-market outcomes.
- Missing depth, missing prints, and unresolved contracts stay null rather than becoming zero or fictional fills.
- Production tick and L2 maker parity invokes `dee_lighter_ladder.py` directly over local Parquet shards with FIFO cash and inventory reconciliation.

## Release checklist

Before making any code, data, or scores public, verify these four checks.

1. Confirm zero wallet addresses, private keys, API keys, live order IDs, or customer transcripts appear in the diff.
2. Keep `private_grader/`, private Parquet archives, `snapshots/`, and `runs/` out of contestant mounts and public releases.
3. Confirm `python3 -B -m unittest discover -s tests -v` passes with zero errors, including AST isolation, zero cheat tokens, 100/100 gold references, and 0 verified passes on broken controls.
4. Freeze model slugs, effort levels, weights, and presets before launching billable model runs.

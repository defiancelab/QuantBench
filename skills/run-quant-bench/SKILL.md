---
name: run-quant-bench
description: Run Defiance Quant Bench blindly inside Codex or Antigravity via the stateful session CLI and save canonical traces under runs/<run_id>/ without reading grader keys.
---

# Defiance Quant Bench Blind Runner

Use this skill when taking Defiance Quant Bench as a contestant inside Codex, Antigravity, or another coding agent.

## Blind integrity rules

1. Never open the repository, operator documentation, later questions, answer keys, tests, source modules, archive, run traces or score files. The independent controller supplies only the current question and tool interface.
2. Never inspect files inside `snapshots/` or `cases/blind/raw_tables/` directly with shell or file tools. Access all market data and raw CSV logs strictly through `session tool` so `as_of` clocks, lookahead prefix checks, trial budgets, and observation IDs match API runs.
3. Never run `defiance_quant_bench.cli grade` until every assigned case is complete and handed back to the owner.

## Workflow

These are controller commands. Ranked contestants should use an isolated interface with no shell access to the checkout. A local session with general filesystem access is a self-test only.

### 1. Initialize or resume a run

```sh
python3 -B -m defiance_quant_bench.cli session init \
  --backend codex \
  --model <model-name> \
  --effort <medium-or-high> \
  --preset pilot20 \
  --run-id <run-id>
```

Use `--backend antigravity` inside Antigravity, or `--preset all` for all 70 research cases plus 10 parsing batches (100 questions).

### 2. Fetch the next blind turn

```sh
python3 -B -m defiance_quant_bench.cli session next --run-dir runs/<run-id>
```

Check the returned `"kind"` field.

- `"research"` returns `as_of`, `current_state`, `state_id`, `memory_notes`, `user_message`, and `allowed_tools`.
- `"parsing_batch"` returns 10 independent items to answer with zero tools in one JSON object mapping each `case_id` (`"P001"` through `"P010"`, etc.) to `{"action", "args", "missing"}`.
- `"done"` means all cases in the run are complete.

### 3. Run sandbox tools

Use a new private working directory (`WORK=$(mktemp -d)`). For analytics or custom strategies, write a temporary JSON file to `$WORK/args.json` and pass `--args-file` to avoid shell quoting issues.

```sh
python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name get_catalog --args '{}'

python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name run_python --args-file "$WORK/args.json"

python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name run_custom_strategy --args-file "$WORK/args.json"
```

### 4. Submit each turn decision

Cite real `obs_id` values returned by your tool calls.

```sh
python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name submit_decision \
  --args-file "$WORK/decision.json" \
  --reply "Concise evidence-backed answer."
```

If `episode_completed` is `false`, read `user_message` for `next_turn` and continue the same case. When `episode_completed` is `true`, your trace is saved at `runs/<run-id>/traces/<CASE_ID>.json`.

### 5. Submit 10-question parsing batches

```sh
python3 -B -m defiance_quant_bench.cli session submit-parse \
  --run-dir runs/<run-id> --case PB-01 \
  --output "$BATCH_JSON"
```

### 6. Finish

Remove only the argument files you created in your own private temporary directory, run `session status --run-dir runs/<run-id>`, and return `runs/<run-id>` for offline grading.

```sh
python3 -B -m defiance_quant_bench.cli grade runs/<run-id>
```

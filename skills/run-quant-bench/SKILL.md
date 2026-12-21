---
name: run-quant-bench
description: Run Defiance Quant Bench blindly as a contestant inside Codex or Antigravity via the stateful session CLI, saving canonical traces into runs/<run_id>/ without reading grader keys.
---

# Defiance Quant Bench Blind Runner Skill

Use this skill when the user asks you (Codex, Antigravity, or another coding agent) to take Defiance Quant Bench as a benchmark contestant and save your run for offline grading.

## Strict Blind Integrity Rules

1. **NEVER** open, read, search, list, or import anything inside `private_grader/`, `docs/COVERAGE.md`, `tests/`, or `defiance_quant_bench/build_raw_logs.py`. Doing so invalidates the benchmark run.
2. **NEVER** read files inside `snapshots/` or `cases/blind/raw_tables/` directly with shell or file tools. All market data and raw CSV logs MUST be accessed strictly through `defiance-quant-bench session tool` so the `as_of` clock, causal anti-lookahead check, trial counter, and observation IDs are enforced identically to API models.
3. **NEVER** run `defiance-quant-bench grade` until after you have finished all assigned cases and handed the run directory back to the owner.

## Workflow

Work inside `/Users/defiance/Desktop/Projects.nosync/defiance-quant-bench`.

### 1. Initialize or resume a run

```bash
python3 -B -m defiance_quant_bench.cli session init \
  --backend codex \
  --model <your-model-name> \
  --effort <medium-or-high> \
  --preset pilot20 \
  --run-id <run-id>
```

Use `--backend antigravity` when running inside Antigravity, or `--preset all` for the full 70 research + 10 parsing batches (100 hard parsing questions).

### 2. Pull the next blind case

```bash
python3 -B -m defiance_quant_bench.cli session next --run-dir runs/<run-id>
```

Read the returned JSON payload carefully:
- If `"kind": "research"`: inspect `as_of`, `current_state`, `state_id`, `memory_notes`, `user_message`, and `allowed_tools`.
- If `"kind": "parsing_batch"`: follow `system_prompt` strictly with zero tools across all 10 items, and submit one canonical JSON object mapping each `case_id` (`"P001"`..`"P010"`, etc.) to `{"action","args","missing"}` via `submit-parse`.
- If `"kind": "done"`: stop and report `runs/<run-id>` to the user.

### 3. Execute research tools inside the sandbox

Call sandbox tools via `session tool` (for Python scripts or custom strategies, write a temporary JSON args file in `/tmp/dqb_args.json` and pass `--args-file` to avoid shell quoting issues):

```bash
# Discover available series and raw tables up to as_of
python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name get_catalog --args '{}'

# Run read-only Python analytics over clamped tables via load_table(name)
python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name run_python --args-file /tmp/dqb_args.json

# Run a custom causal strategy (compute_weights) or backtest or L2 ladder
python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name run_custom_strategy --args-file /tmp/dqb_args.json
```

### 4. Submit each turn's terminal decision

When ready to answer the current user turn, submit the canonical `DecisionRecord` citing real `obs_id` values returned by your tool calls:

```bash
python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/<run-id> --case <CASE_ID> --name submit_decision \
  --args-file /tmp/dqb_decision.json \
  --reply "Concise evidence-backed answer for the user."
```

- If `episode_completed` is `false`, read `user_message` for `next_turn` and continue the same case.
- If `episode_completed` is `true`, your canonical trace is saved to `runs/<run-id>/traces/<CASE_ID>.json`. Move to the next case via `session next`.

### 5. Submit 10-question parsing batches (no tools)

```bash
python3 -B -m defiance_quant_bench.cli session submit-parse \
  --run-dir runs/<run-id> --case PB-01 \
  --output '{"P001":{"action":"build","args":{...},"missing":[]}, ...}'
```

### 6. Finish cleanly

Remove any temporary `/tmp/dqb_*.json` scratch files, run `session status --run-dir runs/<run-id>`, and hand `runs/<run-id>` back so the owner can run offline grading:

```bash
python3 -B -m defiance_quant_bench.cli grade runs/<run-id>
```

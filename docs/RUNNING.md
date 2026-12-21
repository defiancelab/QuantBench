# Running Defiance Quant Bench (API, Codex, and Antigravity)

All three entry points execute the exact same blind questions, `as_of` time clamps, causal-prefix anti-lookahead checks, trial budgets, and production Lighter L2 Parquet engine, and save identical trace files under `runs/<run_id>/` so every model is graded and compared on one leaderboard.

## Presets

- `pilot20` (recommended first run): 20 balanced research cases + 2 parsing batches (20 hard parsing questions) covering 5/5 skills, 8/8 strategy styles, 9/9 markets, 20-year multi-stock, G6 FX, Gold perp MM, simultaneous multi-asset L/S, Lighter L2 Parquet, and 10-turn Dee memory.
- `all`: Full Edition 1 bank (70 research cases + 10 parsing batches = 100 hard parsing questions).
- `--cases CP-01,CE-06,PB-01`: Run any explicit subset of research case IDs and parsing batch IDs.

## Entry Point 1: Direct API (Orbio, OpenRouter, OpenAI, Anthropic, DeepSeek, custom)

Run a dry-run preview first ($0 cost, zero network calls):

```bash
python3 -B -m defiance_quant_bench.cli run \
  --provider orbio \
  --model anthropic/claude-opus-4-5 \
  --effort medium \
  --preset pilot20
```

When ready to execute live calls (resumes automatically if interrupted; stops immediately at `--max-cost-usd`):

```bash
export ORBIO_API_KEY="..."

python3 -B -m defiance_quant_bench.cli run \
  --provider orbio \
  --model <model-slug> \
  --effort high \
  --preset pilot20 \
  --run-id pilot20-model-high \
  --max-cost-usd 25 \
  --live \
  --auto-grade
```

Supported `--provider` values:
- `orbio` (`ORBIO_API_KEY`)
- `openrouter` (`OPENROUTER_API_KEY`)
- `openai` (`OPENAI_API_KEY`)
- `anthropic` (`ANTHROPIC_API_KEY`, native Messages API)
- `deepseek` (`DEEPSEEK_API_KEY`)
- `custom` (pass `--base-url` and `--api-key-env`)

## Entry Point 2: Codex

Give Codex the blind runner skill at `skills/run-quant-bench/SKILL.md` with a prompt such as:

> Read `skills/run-quant-bench/SKILL.md` and run Defiance Quant Bench `pilot20` under `--backend codex --model <model> --effort high --run-id pilot20-codex-high`. Follow the blind integrity rules strictly and stop once `session status` is complete.

Codex will iterate through `session init`, `session next`, `session tool`, and `session submit-parse`, saving every trace into `runs/pilot20-codex-high/`.

## Entry Point 3: Antigravity

Invoke the exact same blind runner skill `skills/run-quant-bench/SKILL.md` inside a fresh Antigravity conversation:

> Read `skills/run-quant-bench/SKILL.md` and run Defiance Quant Bench `pilot20` under `--backend antigravity --model <model> --effort high --run-id pilot20-agy-high`. Follow the blind integrity rules strictly and stop once `session status` is complete.

*(Keep subscription-agent runs tagged with `--backend codex` or `--backend antigravity` so direct API comparisons stay separated cleanly from agent-assisted runs in the leaderboard.)*

## Offline Grading, Diagnosis Reports, and Comparison

Grade or rescore any saved run offline at $0 API cost (generates `verdicts.json`, `scorecard.json`, and `report.md` with per-case failure diagnostics and sealed 30-day unseen OOS returns):

```bash
python3 -B -m defiance_quant_bench.cli grade runs/pilot20-model-high
```

Compare multiple runs side by side across models, effort levels, and backends:

```bash
python3 -B -m defiance_quant_bench.cli compare \
  runs/pilot20-model-a-med \
  runs/pilot20-model-a-high \
  runs/pilot20-codex-high \
  runs/pilot20-agy-high \
  --out runs/leaderboard.md
```

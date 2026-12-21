# Running Defiance Quant Bench

API models, Codex, and Antigravity all execute through the same sandbox, `as_of` clock clamps, lookahead prefix checks, trial limits, and Lighter L2 Parquet replay engine. Every run saves canonical files under `runs/<run_id>/` so all backends land on one leaderboard.

## Presets

| Preset | Research cases | Parsing batches | Notes |
| --- | --- | --- | --- |
| `pilot20` | 20 | 2 batches (20 items) | Covers all 5 skills, 8 styles, 9 markets, 20-year stocks, G6 FX, Gold perp MM, L2 Parquet, and 10-turn memory |
| `all` | 70 | 10 batches (100 items) | Full Edition 1 suite |
| `--cases ID1,ID2` | custom | custom | Pass explicit research case IDs and batch IDs such as `CP-01,CE-06,PB-01` |

## Run via API

Supported `--provider` values are `orbio` (`ORBIO_API_KEY`), `openrouter` (`OPENROUTER_API_KEY`), `openai` (`OPENAI_API_KEY`), `anthropic` (`ANTHROPIC_API_KEY`), `deepseek` (`DEEPSEEK_API_KEY`), and `custom` (with `--base-url` and `--api-key-env`).

Run a zero-cost preview first.

```sh
python3 -B -m defiance_quant_bench.cli run \
  --provider orbio \
  --model anthropic/claude-opus-4-5 \
  --effort medium \
  --preset pilot20
```

Add `--live` to run billable calls. Re-running with the same `--run-id` resumes from the last completed case, and `--max-cost-usd` stops the loop once cumulative cost hits the ceiling.

```sh
export ORBIO_API_KEY="..."

python3 -B -m defiance_quant_bench.cli run \
  --provider orbio \
  --model anthropic/claude-opus-4-5 \
  --effort high \
  --preset pilot20 \
  --run-id pilot20-opus-high \
  --max-cost-usd 25 \
  --live \
  --auto-grade
```

## Run via Codex

Start a Codex session in this repository and instruct it to follow [skills/run-quant-bench/SKILL.md](../skills/run-quant-bench/SKILL.md) with `--backend codex`, `--model <name>`, `--effort <level>`, and `--preset pilot20` (or `all`). Codex drives `session init`, `session next`, `session tool`, and `session submit-parse` without reading `private_grader/`, saving traces under `runs/<run_id>/`.

## Run via Antigravity

Start a fresh Antigravity conversation and point it at the same [skills/run-quant-bench/SKILL.md](../skills/run-quant-bench/SKILL.md) with `--backend antigravity`. Keep subscription-agent runs tagged with `--backend codex` or `--backend antigravity` so direct API comparisons stay separated cleanly in the leaderboard.

## Grade and compare

Grade any saved run offline at zero API cost. This writes `verdicts.json`, `scorecard.json`, and a diagnostic `report.md` showing every missed check and sealed unseen forward return.

```sh
python3 -B -m defiance_quant_bench.cli grade runs/pilot20-opus-high
python3 -B -m defiance_quant_bench.cli compare \
  runs/pilot20-opus-med \
  runs/pilot20-opus-high \
  runs/pilot20-codex-high \
  runs/pilot20-agy-high \
  --out runs/leaderboard.md
```

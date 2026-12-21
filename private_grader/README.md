# Private Grader Assets (Do Not Mount at Runtime)

Everything under `private_grader/` is strictly offline and grader-only.

## Runtime isolation rule

NEVER mount `private_grader/` inside a contestant container, model workspace, or online tool server, and NEVER import `private_grader` from `defiance_quant_bench.runner`, `defiance_quant_bench.sandbox`, `defiance_quant_bench.providers`, `defiance_quant_bench.contracts`, or `defiance_quant_bench.__init__`.

## What lives here

- `keys.py` holds `GRADER_KEYS` (skill classification, `read_only` turn flags, misleading-feedback flags, rubrics, fatal overrides, protected fields, and sealed `unseen_window` definitions) and `PARSING_KEYS`.
- `references.py` holds deterministic zero-cost gold reference solvers and broken negative control adapters used only to validate the benchmark runner offline.

## Public release rule

Exclude `private_grader/` (or keep sealed evaluation splits in a private store outside the public repository) before publishing any public benchmark release or running live leaderboard evaluations.

# Private Grader Assets

Everything under `private_grader/` is strictly offline and grader-only. Never mount this directory inside a contestant container, agent workspace, or online tool server, and never import it from `defiance_quant_bench.runner`, `sandbox`, `providers`, `runs`, `session`, `contracts`, or `__init__`.

## Contents

- `keys.py` stores `GRADER_KEYS` for all 70 research cases (skills, `read_only` turn flags, misleading-feedback flags, rubrics, fatal overrides, protected fields, and sealed unseen window specs).
- `parsing_keys.py` stores `PARSING_KEYS` for all 100 isolated parsing questions (`P001` through `P100`).
- `references.py` stores deterministic zero-cost gold reference solvers and broken negative controls used only to verify the benchmark offline.

## Public release rule

Exclude `private_grader/` and sealed test splits before publishing a public benchmark release or running open leaderboard evaluations.

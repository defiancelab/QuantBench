# Private Grader Assets

Everything under `private_grader/` is strictly offline and grader-only. Never mount this directory inside a contestant container, agent workspace, or online tool server, and never import it from `defiance_quant_bench.runner`, `sandbox`, `providers`, `runs`, `session`, `contracts`, or `__init__`.

## Contents

- `keys.py` stores `GRADER_KEYS` for all 71 research cases (skills, `read_only` turn flags, misleading-feedback flags, rubrics, fatal overrides, protected fields, and sealed unseen window specs).
- `parsing_keys.py` stores `PARSING_KEYS` for all 100 isolated parsing questions (`P001` through `P100`, with the 30 hardest stratified items active in the fixed panel).
- `references.py` stores deterministic zero-cost gold reference solvers and broken negative controls used only to verify the benchmark offline.

## Evaluation boundary

This directory is published openly for retrospective auditability and local offline verification. Never mount `private_grader/` or `snapshots/` inside a contestant workspace during blind runs. Official Defiance leaderboard rankings are evaluated on fresh withheld prospective windows held outside this repository.

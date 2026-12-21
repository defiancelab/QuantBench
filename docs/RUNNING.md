# Running Quant Bench

These commands are for the independent operator in a checkout of the private benchmark repository. Work from the repository root with the Python environment described in the [installation guide](../README.md). The wheel contains runtime code and questions. Offline grading and the verification scripts require the source checkout. Keep the repository, snapshots, API credentials, run directories and evaluator private.

## Validate before spending

```sh
python3 scripts/edition.py verify
python3 scripts/question_index.py --check
python3 scripts/audit_inputs.py
python3 -B -m defiance_quant_bench.cli preflight --preset pm-books
DQB_STRICT_CONTROLS=1 python3 -B -m unittest discover -s tests -v
```

All input and native engine files are included on `main`. The full CI job starts with a clean checkout and no provider credentials. It verifies the market files, installs the operator dependencies, builds the isolated worker, compares the independent coverage report and runs the strict tests. The interfaces job uses a sparse checkout to test the runtime wheel without market assets.

For a standalone operator summary, use the following commands.

```sh
python3 scripts/edition.py engines
python3 -B -m defiance_quant_bench.cli preflight --preset all --details
python3 scripts/audit_inputs.py --output coverage-check.json
python3 -B -m defiance_quant_bench.cli demo --strict
```

`engines` checks the included source bytes. No separate Dee access is required. A mismatch or missing dependency stops the full panel. Use `demo --strict --offline-only` to check the 69-family compatibility subset. Controls use scripted submissions and real replay engines. They make no calls to foundation models. The complete control audit streams every locked visible decision one bar at a time. The optional Studio compiler parity test requires a separate app checkout and is outside the scoring path.

| Preset | Research families | Parsing items | Needs native Lighter modules |
| --- | ---: | ---: | --- |
| `all` | 70 | 100 | Yes |
| `research` | 70 | 0 | Yes |
| `parsing` | 0 | 100 | No market data or Docker required |
| `portable` | 69 | 100 | No |
| `observed` | 39 | 0 | Yes |
| `pilot20` | 20 | 20 | Yes |
| `smoke` | 5 | 10 | Yes |
| `pm-books` | 1 additional family | 0 | No |

`--cases CP-01,PM-X1,PB-01` replaces a preset with specific family or batch IDs. A batch ID always selects its ten items. Use `preflight` with the same selection as the intended run. The portable and recorded-book presets do not generate a full leaderboard score.

## Rehearse the full controller offline

```sh
python3 scripts/verify_operator.py runs/controls-1
```

Choose a fresh destination. The script drives the same API journal and grader with scripted responses in place of paid requests. It runs the intentionally broken and positive controls separately, resumes both, checks that no requests repeat and checks that a second set of weights leaves the original submissions and grades intact. The controller writes both sets of private traces, plus `checks.json` and `paired.json`. Keep these out of contestant workspaces and model rankings.

The Edition 1 reference completed 70 research families and all 100 parsing requests. The primary score was 92.8057. Holding the submissions fixed and weighting outcomes at 40% gave 88.4892. The broken control scored zero in both runs. These are reference checks on the measurement system. Do not use those scores as pass thresholds for models.

## API trials

Set `MODEL_ID` to the provider's exact model name. Use the matching key environment variable for the intended endpoint. The runner supports OpenRouter, OpenAI, Anthropic, DeepSeek, Orbio and an explicitly configured compatible HTTPS endpoint. An endpoint override requires the explicit key variable. Do not pass key values in command arguments. Hardware controls and local adapter tests do not certify that every provider accepts every model or effort setting.

```sh
# Preview only
python3 -B -m defiance_quant_bench.cli run \
  --provider openrouter --model "$MODEL_ID" --effort default \
  --preset pilot20 --run-id pilot-a

# With an operator-approved account and budget, use the provider's own spend limit too.
python3 -B -m defiance_quant_bench.cli run \
  --provider openrouter --model "$MODEL_ID" --effort default \
  --preset pilot20 --run-id pilot-a \
  --max-cost-usd "$RUN_BUDGET" --max-call-usd "$CALL_RESERVATION" --live
```

The controller writes a pending journal entry before each request. The per-call amount must bound the largest possible generation, including the input context. An unreported price consumes the full reservation. This local check cannot force a provider to honor a maximum price. A larger reported charge stops further requests. Reconcile any unknown charge manually before starting a new run. A panel stopped for lack of budget is incomplete and ineligible for grading.

Reusing a run ID under the same configuration resumes a compatible run. It verifies persisted records, uses earlier calls only when request hashes match and refuses unexpected model switches, changed inputs, lost calls or conflicting submissions. A change in budget, model, effort, panel or revision needs a fresh run. Record the model name actually reported by the serving endpoint and flag an unreported identity in any comparison.

## Interactive trials

Use a fresh session for each model. A controller should expose only the current message, permitted tools and their responses. An agent with filesystem access could inspect later tasks, answers and the historical test window. Such a run is useful for a demonstration but cannot support a blind ranking. Anyone who has reviewed the answer keys should use a fresh, isolated context for an independent evaluation.

```sh
python3 -B -m defiance_quant_bench.cli session init \
  --backend codex --model "$MODEL_ID" --effort high --preset pm-books --run-id interactive-a
python3 -B -m defiance_quant_bench.cli session next --run-dir runs/interactive-a
python3 -B -m defiance_quant_bench.cli session tool \
  --run-dir runs/interactive-a --case PM-X1 --name get_catalog --args '{}'
python3 -B -m defiance_quant_bench.cli session status --run-dir runs/interactive-a
```

Use `--args-file` for JSON supplied to a research tool. End each turn with `submit_decision`. Submit a parsing batch as a single object using `session submit-parse --run-dir runs/interactive-a --case PB-01 --output "$BATCH_JSON"` in a run that includes PB-01. No Python, market or research tools are allowed on the parsing track.

## Grade and compare

```sh
python3 -B -m defiance_quant_bench.cli grade runs/pilot-a
python3 -B -m defiance_quant_bench.cli rescore runs/pilot-a --performance-weight 0.40
python3 -B -m defiance_quant_bench.cli compare runs/pilot-a runs/pilot-b --out comparison.md
```

Grade re-executes tool receipts and evaluates the locked strategies without returning test evidence to the contestant. Preserve `manifest.json`, `calls/` for API trials, `traces/`, `parsing/`, `verdicts.json`, `scorecard.json` and `report.md`. Raw model answers may contain sensitive text. Do not commit them.

`rescore` and `compare` also accept `--skill-weights weights.json`, a five-key object such as `{"build":40,"iteration":25,"diagnosis":15,"parsing":12,"grounding":8}`. Weights must sum to 100. Rescoring writes separate weight-specific outputs. Comparison requires distinct run IDs with identical questions, data, budget and runtime. Raw scores under alternate weights are sensitivity analyses. Declare the primary weights before the trial.

## Check whether a lead depends on the question mix

Name the reference run before looking at scores. First grade both complete API runs. Then run the comparison from the same operator checkout.

```sh
python3 scripts/paired_comparison.py runs/reference runs/challenger --out paired.json
```

The output gives the challenger minus reference in score points, per-skill wins, ties and losses, a question-resampling range and the difference after omitting each market. It retains the grading, panel, runtime and run identifiers, provider-reported models and accounted cost. Both runs must use the same panel, grading version, environment and temperature. Use the primary weights. The report excludes subsets, mixed interfaces and missing provider identities.

See [the sampling rules](METHODOLOGY.md#paired-comparisons). Keep runs separate for different models, effort levels and repetitions. A repeated trial should use a new run ID. Do not select the highest-scoring repetition.

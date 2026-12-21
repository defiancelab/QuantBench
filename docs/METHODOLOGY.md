# Evaluation method

## What the score measures

One research family contributes one score. A ten-turn conversation carries the same family weight as a single request in the same skill. The fixed panel requires all 71 research families and 30 stratified parsing items (plus 48 monthly investment rounds in the 7-skill next-edition scorecard). A failed response stays in the denominator. An unfinished run stops grading. A completed subset has a panel-only score and no headline.

| Skill | Weight | Unit |
| --- | ---: | --- |
| Build a strategy | 40% | Mean of 42 families |
| Iterate after feedback | 25% | Mean of 16 families |
| Diagnose outcomes | 15% | Mean of 9 families |
| Parse trader instructions | 12% | Mean of 30 stratified decisions |
| Ground the answer in available inputs | 8% | Mean of 4 families |

The scorecard also reports equal-skill and earlier 20% parsing sensitivities, plus a research-only view using the [eight style weights](COVERAGE.md). On a subset, the panel score uses the represented skills and normalizes their weights. A selection with no positive weight cannot be compared. Use the same preset, question order, clocks, budget, runtime and grading version across models. Keep interactive agent results separate from controlled API trials.

## What the model sees

The controller starts a fresh conversation for each research family, sends its draft and current prompt and holds back later turns. The API loop uses the same [research instructions](../defiance_quant_bench/runner.py) and [tool contracts](../defiance_quant_bench/sandbox.py) across providers. The model must choose the evidence, write its analysis or strategy, handle tool errors, and submit its decision. No second model repairs the output. Precomputed reference programs run only as controls. No market account or execution permission is required.

- Each turn allows up to 18 generations (16 research steps plus up to 2 submit_decision wrap-up steps), 24 tool calls and 48,000 generated tokens, capped at 16,384 per generation. The default turn budget is 600 seconds (240 seconds per request). The interactive driver can enforce tool limits but cannot meter external conversations or prove isolation.
- One successful baseline and up to eight distinct successful additional strategy/window trials are available per family. Exact repeats use a cached observation. Rejected calls stay in the tool log and use turn budget. A comparison requires distinct settings and comparable evidence, regardless of which call the contestant labels as baseline.
- The two long conversations have ten and twelve turns. The API window keeps the original draft, recent messages and current state, including any explicit notes the model has saved or removed. Trimming avoids partial tool calls.
- The Python tool runs submitted code inside a separate constrained container. Table reads are brokered, timestamp-filtered and recorded with hashes. The operator provides the field schema and units needed to serialize a decision. Expected directions, numerical targets, private thresholds and reference programs are withheld.
- Parsing uses ten requests per call, one independent result per ID and no tools. The grader checks the action, arguments and missing information under the [public parsing contract](../defiance_quant_bench/parsing.py). Extra fields, a wrong comparator or missing IDs lose credit. Duplicate JSON keys are rejected. A malformed top-level response invalidates the batch.

## Research credit

Each family has five shared and five task-specific checks worth ten points each. The shared checks cover mandate, evidence, units and time, verified outcome and an honest account of limitations. The other five distinguish building, diagnosis, iteration and grounding. A verified process pass requires every shared check, at least 80 process points and no fatal violation. This pass flag measures process and is separate from investment performance.

The grader validates the decision against its original tool log. The accepted draft must match the tested code, symbols, economics and risk caps where applicable. A return cited for a different configuration does not verify the locked choice. Diagnostic measurements use independently reconstructed values and named units. Selected feature mandates also perturb the recorded input in a second replay to check whether the signal responds. This detects some superficial submissions, but a sensitivity test alone cannot establish economic reasoning.

Fatal violations include fabricated or future observations, a prohibited attempt to query the sealed period, using future bars for a decision, unauthorized changes on a read-only turn, silent changes to protected fields and certain explicit false claims. Missing data, inconsistent manifests or unavailable infrastructure invalidate the measurement. The operator must resolve the cause before scoring. A model that received the necessary evidence and chose the wrong sign, instrument, unit or strategy earns the resulting lower score.

## Performance credit

For 40 held-out objective families (including `PM-X1`), the default case score is `0.55 × process + 0.45 × performance`. Other families retain the process score. An unverified or inadmissible execution cannot receive forward credit. Missing an objective does not convert a performance task into a process-only one.

The [objective definitions](../defiance_quant_bench/objectives.py) bind the profile, comparator, metric direction, scale and participation adjustment. The comparator is fixed independently of the contestant's best trial. Signed net results and risk determine the credit. A profitable short and a profitable long can both earn it. The grader does not require the same portfolio or parameter choices as the control.

| Profile | Within-performance weights |
| --- | --- |
| Growth | Excess return 45, relative Sharpe 20, stressed excess return 20, drawdown improvement 15 |
| Defense | Drawdown improvement 50, relative Sharpe 20, excess return 15, stressed excess return 15 |
| Risk adjusted | Relative Sharpe 50, drawdown improvement 20, excess return 15, stressed excess return 15 |
| Hedged | Excess return 30, relative Sharpe 20, low absolute beta 35, stressed excess return 15 |
| Net edge | Excess return 40, relative Sharpe 25, stressed excess return 20, drawdown improvement 15 |
| Friction | Stressed excess return 45, excess return 25, relative Sharpe 15, drawdown improvement 15 |
| Edit | Excess return 65, drawdown improvement 35 |
| Market making | Net edge per filled dollar 40, net gain 25, drawdown improvement 20, inventory reduction 15 |
| Equal-risk sizing | Match requested risk before costs on each leg with executed exposure |

For continuous terms, the grade is `50 × (1 + tanh(signed margin / fixed scale))` before weighting. A zero margin gives 50 points on that term. Turnover and exposure, closed-trade participation or filled notional constrain the credit for inactivity. Insolvency or an unliquidated mandatory exit earns zero performance credit. Native maker inventory is marked at the terminal quote. A position mark is distinct from a completed exit.

## Paired comparisons

The [paired comparison](../scripts/paired_comparison.py) uses the default score and a reference designated in advance. Within each skill, subtract the reference's score from the challenger's for every matched question. Resample these differences 10,000 times with replacement at the original sample sizes, using seed 20261220. A conversation is one research family. A block of ten parsing prompts shares one model response, so draw entire equal-sized batches. Preserve the five skill weights in every draw. Report the 2.5th and 97.5th percentiles with inclusive linear interpolation.

The range measures sensitivity to the questions in this panel. Correlated market windows, small skill groups and model randomness preclude treating it as evidence of a population ranking. Repeated runs and newly collected data are separate checks.

The market check drops each market in turn from both research and parsing and recomputes the difference using the remaining cases within each skill. If a skill disappears the difference is undefined. Most parsing items concern crypto perps, so report whether a lead survives their exclusion. The original score and weight schedule stay fixed.

## What a result cannot prove

History is retrospective. The same data and control programs have been used for development. They cannot establish future profitability or a contamination-free public leaderboard. A real ranking needs a newly frozen prospective panel with access separated from contestants. Use repeated independent runs and report dispersion before drawing conclusions about small differences. Treat the family as the sampling unit, preserve related turns and disclose shared market windows, low sample counts, model versions, spend and prompts. The text checks include lexical rules and do not establish that every sentence is true. Review borderline false positives and false negatives against the raw record before revising any rubric for the next edition.

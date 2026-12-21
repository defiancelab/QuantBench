# Frozen operator inputs

The repository includes [96 market CSVs](ed1_verified/), their [source manifest](ed1_verified/manifest.json), [six native event files](replay-v2/flow/), [recorded Polymarket contracts](rolling-books/) and [two native replay modules](replay-v2/engines/). See [how to verify them](../data/README.md) and the [per-family calendar](../data/coverage.json).

Never mount this tree inside the contestant sandbox. It contains the grading windows. The operator mediates availability through the point-in-time tools.

## Source and scope

The files `dee_lighter_ladder.py` and `dee_lighter_tape.py` are byte-for-byte snapshots from [Defiance's replay source](https://github.com/defiancelab/dee/tree/3427dbb31b82b22f98692c62815ea3d1256ae14c/pods/us-east/app). The controller verifies both SHA-256 digests before import. It calls the event loader, terms parser and simulator with frozen files only. It does not use the source module's optimizer or its live cache. The model must choose and compare its own proposed terms.

This is an internal operator distribution. Retain the provenance and applicable rights of the original providers. The data download omits the engine code. A full checkout already has both engines. Additional acquisition caches and new candidate captures stay ignored by Git.

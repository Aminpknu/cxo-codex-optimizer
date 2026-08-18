# Phase 0 — Baseline protocol

CXO must establish a pre-optimization baseline before claiming savings.

## Unit of analysis
One completed development stage.

## Required when available
- stage ID and objective
- PASS/FAIL/PARTIAL outcome
- start and end Git commits
- changed files
- test and quality-gate outcome
- Codex model and reasoning level
- retries
- input, cached-input, and output tokens
- credits consumed

Unknown values stay `null`. They are never estimated unless a future estimator is clearly stored as an estimate rather than observed usage.

## Primary metric

`Codex credits / successful completed stage`

Secondary metrics include retries per stage, first-attempt success, model mix, context size, and repeated repository exploration.

## Initial collection target
Collect 5–10 representative historical stages from one project before comparing CXO-assisted runs.

## Import

```bash
cxo init
cxo baseline import path/to/stage.json
cxo status
```

Real baseline records belong under `.cxo/` and must not be committed to a public repository.

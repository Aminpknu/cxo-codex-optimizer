# CXO implementation roadmap

## Phase 0 — Baseline
Capture historical successful/failed stages without optimization.

## Phase 1 — Foundation — current
- `cxo init`
- SQLite schema
- Git-state collector
- `cxo status`
- baseline JSON import

## Phase 2 — Handoff
Build `cxo handoff`: Codex output + Git + tests + usage → compact, evidence-backed ChatGPT handoff.

## Phase 3 — Preflight
Build `cxo preflight`: next-stage prompt + verified history → minimal context and recommended execution policy.

## Phase 4 — Codex telemetry
Capture official machine-readable Codex run usage automatically.

## Phase 5 — Cheap intelligence
Add provider-agnostic summarization/classification through a routing gateway; local models first where practical.

## Phase 6 — Adaptive routing
Recommend Codex model/reasoning based on novelty, complexity, risk, previous outcomes, and remaining allowance.

## Phase 7+ — Benchmarking, learning, dashboard, direct execution, MCP/skill integration
Only after the core loop demonstrates lower credits per successful stage.

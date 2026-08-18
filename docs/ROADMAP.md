# CXO implementation roadmap

## Phase 0 — Baseline
Capture historical successful/failed stages without optimization.

## Phase 1 — Foundation — complete
- `cxo init`
- SQLite schema
- Git-state collector
- `cxo status`
- baseline JSON import

## Phase 2 — Capture + handoff — complete
- deterministic handoff rendering from stored stage evidence
- latest-stage lookup or explicit `--stage` selection
- `.cxo/handoffs/latest.md` copy/paste artifact
- `cxo capture begin` records the clean pre-stage Git checkpoint
- `cxo capture finish` records Git/report/test evidence without hand-written JSON
- conservative parsing only from explicitly recognized report headings
- missing telemetry remains explicitly `unknown`

## Phase 3 — Preflight — next
Build `cxo preflight`: next-stage prompt + verified history → minimal context and recommended execution policy.

## Phase 4 — Codex telemetry
Capture official machine-readable Codex run usage automatically.

## Phase 5 — Cheap intelligence
Add provider-agnostic summarization/classification through a routing gateway; local models first where practical.

## Phase 6 — Adaptive routing
Recommend Codex model/reasoning based on novelty, complexity, risk, previous outcomes, and remaining allowance.

## Phase 7+ — Benchmarking, learning, dashboard, direct execution, MCP/skill integration
Only after the core loop demonstrates lower credits per successful stage.

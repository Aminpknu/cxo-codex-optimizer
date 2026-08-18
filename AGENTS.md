# CXO agent instructions

## Goal
Build CXO as a local-first optimizer for staged Codex workflows. Optimize successful-stage credit cost, not raw token reduction.

## Development rules
- Prefer deterministic Python/Git/SQLite logic before adding LLM calls.
- Never commit real Codex transcripts, API keys, auth files, or local `.cxo/` state.
- Unknown usage/model data must remain `null`; never infer it.
- Keep routing provider-agnostic. Third-party cloud calls are disabled by default.
- Preserve traceability from stored knowledge to stage and Git commit.

## Validation
Run before committing:

```bash
pytest
ruff check .
mypy src/cxo
```

## Current milestone
Phase 1 foundation: project initialization, SQLite schema, Git-state collection, and Phase-0 baseline import.

# Contributing

Thank you for considering a contribution to CXO.

## Development setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

## Quality gates

```bash
pytest
mypy src/cxo
ruff check .
```

## Contribution principles

- Preserve local-first privacy defaults.
- Keep external model execution explicit.
- Do not infer missing telemetry, credits or costs.
- Keep learned routing advisory and safety-floor constrained.
- Add deterministic tests for behavioral changes.
- Never include real `.cxo/` state, transcripts, secrets or private prompts.

Open an issue before a large architecture change so scope and safety implications can be discussed first.

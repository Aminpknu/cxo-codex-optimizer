## Summary

Describe the user-facing change and why it is needed.

## Verification

- [ ] Tests added or updated
- [ ] `pytest` passes
- [ ] `mypy src/cxo` passes
- [ ] `ruff check .` passes
- [ ] `git diff --check` passes

## Safety and privacy

- [ ] No real `.cxo/` state, prompts, transcripts, credentials, or secrets are included
- [ ] External/model execution remains explicit
- [ ] Unknown telemetry or credits are not inferred
- [ ] Learning and routing safety floors are preserved

# Fresh-stage capture

CXO v0.3 adds a deterministic two-step capture workflow for new Codex stages.

## 1. Begin before Codex

Run from the target Git repository while the worktree is clean:

```bash
cxo capture begin M5 --objective "Implement the next verified stage"
```

CXO stores the current Git commit locally under `.cxo/stages/`. A dirty worktree is rejected because it would make stage attribution ambiguous.

## 2. Run Codex normally

Continue using your preferred Codex interface. At the end, save the final Codex report to the private path printed by `cxo capture begin`, normally `.cxo/reports/<stage>.md`. The report itself is not copied into the CXO SQLite database.

For best deterministic extraction, use explicit headings such as:

```markdown
## Verification
- Tests: 19 passed
- Ruff passed

## Decisions
- Keep the canonical dataset builder.

## Failed approaches
- Rejected direct interpolation.

## Open questions
- Carbon-intensity evidence remains unresolved.
```

CXO only extracts evidence from recognized headings. It does not summarize arbitrary prose in v0.3.

## 3. Finish after Codex

```bash
cxo capture finish M5 --status PASS --tests "19 passed"
```

Use `--report PATH` only when the report is stored somewhere else. Optional flags can preserve known telemetry or evidence:

```text
--quality-gate "Ruff passed"     repeatable
--decision "..."                repeatable
--failure "..."                 repeatable
--open-question "..."           repeatable
--model terra
--reasoning medium
--retries 0
--input-tokens 12345
--cached-input-tokens 10000
--output-tokens 1500
--credits 3.2
```

Unknown values should be omitted. CXO stores them as `unknown` in the handoff instead of guessing.

## Output

`capture finish` stores the structured stage evidence and automatically writes:

```text
.cxo/handoffs/<stage>.md
.cxo/handoffs/latest.md
```

Paste `latest.md` into ChatGPT for the next-stage assessment.

## Privacy

`.cxo/` remains local and Git-ignored. The full report is read for explicit structured sections but is not stored in SQLite. The capture receipt records only the report filename, timestamp, end commit, and changed-file count.

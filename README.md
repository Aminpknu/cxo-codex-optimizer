# CXO — Codex eXecution Optimizer

CXO is a local-first preflight and handoff layer for staged Codex development workflows.

Its goal is simple:

> Reduce Codex credits consumed per successfully completed development stage by reusing verified project history instead of paying the agent to rediscover the same information.

CXO is **not** another generic coding agent, memory product, or usage dashboard. It is designed to sit between planning and execution:

```text
ChatGPT → CXO preflight → Codex → CXO handoff → ChatGPT → repeat
```

## Current status

**P10 safe end-to-end run orchestration.** The repository currently provides:

- local `.cxo/` project initialization
- SQLite schema for projects, stages, runs, usage, decisions, failures, files, and procedures
- Git-state collection
- Phase-0 baseline JSON validation/import
- `cxo status`
- `cxo usage` read-only account telemetry via the local Codex App Server
- `cxo stages` read-only, project-scoped stage history
- `cxo stage show <STAGE_ID>` read-only detailed stage inspection
- `cxo stage compare <LEFT_STAGE_ID> <RIGHT_STAGE_ID>` read-only stage comparison
- compact, budgeted deterministic `cxo preflight` generation from stored stage evidence
- fresh-stage `cxo capture begin` / `cxo capture finish` workflow
- conservative parsing of explicitly headed Codex report evidence
- Git checkpoint and changed-file capture
- `.cxo/handoffs/latest.md` for copy/paste back into ChatGPT
- privacy-first defaults
- safe `cxo run` planning, PF2/manual-Codex preparation, and compact run history

The next product milestone is `cxo preflight`.

## Quick start

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"

cxo init
cxo status
cxo doctor
cxo usage
cxo baseline import examples/baseline_stage.example.json
cxo status
cxo stages
cxo stages --status PASS --limit 10
cxo stages --json
cxo stage show M5
cxo stage show M5 --json
cxo stage validate M5
cxo stage validate M5 --json
cxo stage compare M4 M5
cxo stage compare M4 M5 --json
cxo handoff
cxo preflight next-task.md --top-k 3 --context-budget-chars 3500
cxo providers
cxo providers --json
cxo route next-task.md
cxo route next-task.md --json
cxo run next-task.md --dry-run --json
cxo run next-task.md
cxo run history
cxo run show <RUN_ID>
cxo routing stats
cxo routing stats --json
cxo local configure --model qwen3:1.7b
cxo local status --json
cxo local run next-task.md
cxo local history --limit 20
cxo benchmark init tiny-case tiny-task.md --accept "python -m pytest tests/test_models.py"
cxo benchmark model set codex-luna --model gpt-5.6-luna
cxo benchmark run tiny-case --tier codex-luna --dry-run
cxo benchmark results tiny-case --json
cxo benchmark compare tiny-case

# Fresh stage capture
cxo capture begin M5 --objective "Implement the next verified stage"
# Run Codex and save its final report to the private path printed by CXO.
cxo capture finish M5 --status PASS --tests "19 passed"
```

## Why baseline first?

CXO will not claim a token or credit saving based on shorter prompts alone. The primary benchmark is:

```text
Codex credits consumed / successful completed stage
```

A shorter context that causes retries may be worse than a larger context that succeeds once.

See [docs/PHASE0_BASELINE.md](docs/PHASE0_BASELINE.md).

## Privacy

Real Codex history and local optimizer state live under `.cxo/`, which is ignored by Git. Do not commit:

- Codex transcripts
- `auth.json`
- API keys or `.env` files
- private prompts
- the real CXO SQLite database

Public examples must be synthetic or deliberately sanitized.

Third-party cloud providers are **disabled by default** in the generated config.

`cxo usage` starts the installed local `codex app-server` and uses its standard JSONL
account endpoints. It does not run a Codex task, read or print `auth.json`, modify the
repository, or consume reset credits. Use `cxo usage --json` for a machine-readable view.

`cxo stages` only reads the selected project's stored stage records. It renders unknown
execution and token values as `unknown` (or `null` in JSON), and orders finished captures
newest first; legacy records without a completion timestamp fall back to insertion time,
then their SQLite stage ID.

`cxo stage show <STAGE_ID>` inspects a single stage in the selected project, including its
stored evidence, execution settings, token accounting, and concise imported-telemetry
provenance. Missing values remain `unknown` in text and `null` in JSON; it never contacts
Codex or changes the database.

`cxo stage compare <LEFT_STAGE_ID> <RIGHT_STAGE_ID>` uses the same conservative stage-detail
accounting to compare stored evidence, execution settings, imported telemetry, changed files,
and known right-minus-left token deltas. It is project-scoped and read-only; missing values stay
`unknown` in text and `null` in JSON.

`cxo stage validate <STAGE_ID>` is a project-scoped, read-only consistency audit. It reports
individual PASS/WARN/FAIL checks in text or JSON. Stored status, Git SHA shape, changed-file
determinism, and telemetry structure are mandatory; missing optional verification or execution
evidence is advisory and remains unknown. No imported telemetry is valid when the authoritative
stage record is complete. Any FAIL exits non-zero; PASS and WARN
exit zero. Explicit stage values remain authoritative over imported telemetry, and credits are
never derived from tokens.

`cxo doctor` is a deterministic, read-only local health check. It verifies Python, the CXO
package, Git state, private `.cxo` state, the SQLite database, and safe Codex CLI/App Server
capabilities without starting an agent or calling an external service. Use `cxo doctor --json`
for the same structured results. Python, package, repository, initialized database, Codex, and
privacy checks are mandatory; a dirty working tree and a pending additive database migration are
advisory warnings.

`cxo preflight <prompt-file>` produces a compact paste-ready context pack using only
project-scoped local evidence. `--top-k` remains a maximum number of relevant historical
stages, not a quota. `--context-budget-chars` (default: 3500) caps historical context only;
the verbatim user task is excluded from that budget and appears exactly once.

## Safe run orchestration (P10)

`cxo run <prompt-file>` ties together deterministic classification, P6A routing
evidence, P8 learned preferences, configured-provider availability, and PF2
preparation. Its normal mode is deliberately safe: it **never** invokes Codex,
another cloud provider, or a benchmark. For bounded coding work it writes (or
reuses) a compact PF2 preflight and tells you to paste it into Codex Desktop.
Even a recognized deterministic procedure is displayed rather than run by
`cxo run`; CXO never synthesizes shell commands from task prose.

Use `cxo run <prompt-file> --dry-run` to inspect the complete disposition without
writing a preflight or a run row. It performs no local generation either. `cxo run`
records only compact project-scoped provenance—hashes, paths, IDs, policy versions,
and status—not the raw task, PF2 body, model response, transcript, credentials, or
environment dump. `cxo run history` and `cxo run show <RUN_ID>` inspect those records.

P8 preferences remain advisory: a provisional `codex-terra` preference is shown as
benchmark evidence but does not rewrite the P6A effective route, lower a safety
floor, or make Terra executable. Provider configuration alone determines whether a
route is executable. High-risk, architecture, and refactor work stays manual and
requires its existing safety confirmation.

For a P5B-eligible `cheap-local` task, `cxo run` reports `LOCAL_AVAILABLE` and does
not generate by default. `cxo run <prompt-file> --execute-local` is the explicit
opt-in to the existing loopback-only Ollama path; it has no cloud/Codex fallback and
keeps its local token telemetry separate from Codex telemetry. Use `cxo run complete`
only to link a run to an already verified `stage:` or `local:` outcome; capture/local
evidence remains authoritative for learning.

## Advisory routing (P6A)

`cxo route <prompt-file>` first calculates the fixed P5A **baseline**, then calculates an
evidence-aware **adaptive** recommendation from structured local CXO telemetry. The **effective**
route is the advice to use now. P6A defaults to `routing.mode = "shadow"`: the baseline remains
effective even where adaptive evidence suggests a different tier. Setting `routing.mode =
"adaptive"` permits an eligible change only after all safety and availability gates pass.

Routing is advisory and never runs a task, changes Codex settings, calls a model, or spends
provider credits. It stores only decision metadata and a SHA-256 prompt hash—never prompt or
response text—and reports `external_call_occurred: false`. Normal text is explanatory; `--json`
includes signals/class, baseline/adaptive/effective tiers, evidence, safety floor, availability,
policy mode/version, and provenance. `cxo routing stats` provides the same project-scoped,
metadata-only evidence summary by task class and tier.

The normalized tiers are `deterministic`, `cheap-local`, `cheap-coding`, `codex-luna`,
`codex-terra`, and `codex-sol`. The policy only selects deterministic when a known local CXO
procedure can satisfy the request, uses cheap tiers for clearly bounded low-risk work, and keeps
destructive, security-sensitive, ambiguous high-impact, and broad architectural work on a
conservative Codex route with escalation advice.

Down-routing needs at least three comparable completed outcomes, a success rate of at least 0.90,
no recent comparable failure, an available configured tier, no ambiguity, and no safety-floor
conflict. `ACCEPT` and verified stage `PASS` count as success; `REVIEW` is not a clean success;
`FAIL` blocks or escalates. High-risk, architecture/refactor, ambiguous high-impact, exact
deterministic, and local-execution boundaries are hard constraints. In particular, cheap-local
evidence never routes coding/edit work to cheap-local. Missing Luna/Terra/Sol comparisons remain
insufficient evidence rather than inferred model performance.

`cxo providers` lists only provider/model metadata from private `.cxo/providers.json`; the
generated file starts empty, contains no secrets, and is Git-ignored. Missing or malformed
configuration safely falls back to disabled normalized placeholders. Optional LiteLLM support is
an adapter boundary only in P5A and is never called by route advice. Provider privacy metadata is
shown so a future execution phase can make an informed choice.

Exact monetary cost and weekly Codex-credit use remain unknown unless explicitly measured. CXO
does not infer credits from tokens and does not claim routing or token savings equal credit savings.

## Controlled Codex benchmarks (P7A)

`cxo benchmark` is an explicit calibration tool, not a general `cxo run` command. A case freezes
the prepared-prompt hash, starting commit, task class, PF2/raw condition, reasoning effort, and
deterministic acceptance commands before any result exists. Prompts and raw Codex JSONL remain in
private `.cxo/benchmarks/`; SQLite stores only hashes and compact metadata.

Every requested model run uses a detached disposable Git worktree outside the main worktree, checks
the frozen commit, runs fresh `codex exec --json --ephemeral` with `workspace-write`, captures
telemetry and acceptance, then asks Git to remove that exact worktree. Failed cleanup reports the
retained path. The main tree must be clean and is never used for benchmark edits.

Concrete models are unavailable until explicitly configured with `cxo benchmark model set`. The
mapping has metadata only and no credentials. `--dry-run` validates mapping, frozen case, worktree
plan, effort, and acceptance commands with zero model call and zero persistent result. A real run
may consume Codex allowance or credits.

Failures remain visible but are excluded from cheapest-success proxies. Tokens are only a work
proxy—never converted into credits or an automatic winner. Project-scoped benchmark PASS/FAIL data
feeds P6A routing statistics by task class and tier; P6A remains shadow mode with its safety floors.
Comparative evidence remains insufficient until at least three successful comparable outcomes exist.

## Architecture direction

## Local Ollama execution (P5B)

`cxo local` is an explicit, loopback-only, non-coding path for tasks P5A routes to
`cheap-local`. Configure it once with an installed local model (the default example is
`qwen3:1.7b`):

```bash
cxo local configure --model qwen3:1.7b
cxo local status
cxo local run short-summary.md
cxo local history --json
```

P5B sends the prompt only to the configured local HTTP Ollama endpoint (default
`http://127.0.0.1:11434`) and rejects non-loopback endpoints. It never edits files, runs
commands/tests, supplies repository files, uses tools, or automatically falls back to cloud or
Codex. Deterministic requests return their exact CXO procedure instead, and coding, risky, or
ambiguous tasks are refused with escalation advice.

Each generation has a deterministic result status: `ACCEPT` passed the local safety/shape checks;
`REVIEW` preserves the answer but requires manual review; `FAIL` means no acceptable result was
produced. Local telemetry is metadata-only: it stores a prompt SHA-256 and timing/token fields,
never raw prompt or response. **LOCAL MODEL TOKENS are not Codex tokens or Codex credits** and are
never mixed into usage, routing statistics, or weekly-credit reporting. Credits remain unknown
unless directly measured; CXO never derives them from either token category.

CXO follows an escalation hierarchy:

1. deterministic Git/Python/SQLite logic
2. optional local or cheap model for extraction/classification
3. Codex Luna/Terra/Sol only where the coding task requires it

Alternative-model integrations are intentionally not part of Phase 2. Provider selection will be benchmark-driven, not vendor-specific.

## Roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md).

## Development

```bash
pytest
ruff check .
mypy src/cxo
```

## License

TBD before the first public release. No third-party source code is vendored in the current foundation.

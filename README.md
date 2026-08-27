# CXO — Codex eXecution Optimizer

[![CI](https://github.com/Aminpknu/cxo-codex-optimizer/actions/workflows/ci.yml/badge.svg)](https://github.com/Aminpknu/cxo-codex-optimizer/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![Tests](https://img.shields.io/badge/tests-115%20passed-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)
![Privacy](https://img.shields.io/badge/privacy-local--first-success)
![Cloud execution](https://img.shields.io/badge/cloud%20execution-explicit%20only-orange)

**CXO is a local-first orchestration and evidence layer for Codex development workflows.**

It reduces repeated project rediscovery, prepares compact verified context, routes tasks conservatively, benchmarks model tiers on frozen tasks, and learns from verified outcomes — without silently starting a cloud model.

> Independent experimental developer tool. It is not an official OpenAI product.

<p align="center">
  <img src="docs/assets/cxo-social-preview.png" alt="CXO workflow and controlled evidence" width="100%">
</p>

```text
Task
  ↓
CXO run
  ├─ deterministic procedure
  ├─ local Ollama execution (explicit opt-in)
  └─ compact PF2 preparation for Codex Desktop
          ↓
     verified outcome
          ↓
 telemetry + learning
```

## Why CXO exists

A coding agent can spend substantial context rediscovering facts the project already established: previous decisions, failed approaches, relevant files, verification results, and model performance. CXO keeps that evidence local and reuses only the parts relevant to the next task.

The optimization target is not “shortest prompt.” It is **less measured work per successful, verified stage**.

## What it provides

- **Safe end-to-end orchestration** through `cxo run`
- **Deterministic routing** for known local procedures
- **PF2 compact preflights** with budgeted, relevance-ranked project history
- **Explicit local execution** through loopback-only Ollama for suitable low-risk tasks
- **Manual Codex preparation** for coding work; no automatic cloud execution
- **Stage capture and Git evidence** for verified outcomes
- **Codex Desktop and CLI telemetry** with conservative token accounting
- **Isolated model-tier benchmarks** in disposable Git worktrees
- **Evidence-aware learning** from successful, failed, and revalidated outcomes
- **Project isolation and privacy-first persistence** under ignored `.cxo/` state

## Controlled evidence

A three-case bounded-coding comparison used the same frozen prompts, starting commits, acceptance checks, and Medium reasoning effort for Luna and Terra.

| Result across 3 matched cases | Luna | Terra |
|---|---:|---:|
| Verified passes | 3/3 | 3/3 |
| Elapsed time | 256.1 s | **145.5 s** |
| Uncached input tokens | 81,353 | **51,729** |
| Output tokens | 8,224 | **5,119** |
| Reasoning tokens | 2,216 | **1,501** |
| Measured work proxy | 91,793 | **58,349** |

On this small controlled sample, Terra used **36.4% less measured token-work proxy** and completed the cases **43.2% faster**. This is **not** a claim about Codex credits or price; credits were unavailable and remain unknown.

See [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md) for the methodology, evidence rules, and limitations.

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate

pip install -e ".[dev]"

cxo init
cxo status
```

Create a task file and ask CXO to plan it:

```bash
cxo run task.md --dry-run
cxo run task.md
```

For a bounded coding task, CXO may return:

```text
Disposition: CODEX_PREPARED
Effective route: cheap-coding
Learned Codex preference: codex-terra (provisional)
External call: false
PF2 preflight: .cxo/preflights/...
Next action: paste the prepared preflight into Codex Desktop
```

For a suitable low-risk local task:

```bash
cxo local configure --model qwen3:1.7b
cxo local status
cxo run task.md --execute-local
```

Local execution is explicit and has no silent cloud fallback.

## Core workflow

### 1. Plan

```bash
cxo run task.md --dry-run --json
```

CXO reports the task class, baseline/adaptive/effective tier, safety floor, provider availability, learned evidence, and planned disposition. Dry-run persists nothing and executes nothing.

### 2. Prepare or execute safely

```bash
cxo run task.md
```

- deterministic tasks return a known procedure;
- cheap-local tasks remain advisory unless local execution is explicitly requested;
- coding tasks prepare PF2 for manual Codex Desktop execution.

### 3. Verify and capture

```bash
cxo capture begin STAGE_ID --objective "..."
# run and verify the stage, then save the final report
cxo capture finish STAGE_ID --status PASS --tests "115 passed"
```

### 4. Learn

```bash
cxo learning refresh --dry-run --json
cxo learning refresh --json
cxo learning show --json
```

Learning is append-only, project-scoped, and advisory. It never lowers safety floors or enables a provider.

## Useful commands

```text
cxo status
cxo run PROMPT_FILE [--dry-run] [--execute-local] [--json]
cxo run history
cxo run show RUN_ID
cxo preflight PROMPT_FILE
cxo stages
cxo stage show STAGE_ID
cxo stage compare LEFT RIGHT
cxo stage validate STAGE_ID
cxo local status|run|history
cxo benchmark init|run|results|compare|revalidate
cxo learning refresh|show|history
cxo usage
cxo doctor
```

## Safety model

CXO deliberately separates **recommendation**, **availability**, and **execution**.

- `cxo run` does not automatically invoke Codex or another cloud provider.
- Learned preferences remain advisory and cannot lower P6 safety floors.
- Benchmark model mappings do not enable production providers.
- Local execution is loopback-only and explicit.
- Unknown token, effort, retry, or credit fields remain unknown; CXO does not infer them.
- Infrastructure failures are not misclassified as model-quality failures.

## Privacy

Real optimizer state lives under `.cxo/` and is ignored by Git.

Do not commit:

- `.cxo/cxo.sqlite` or other private `.cxo/` artifacts;
- private prompts, preflights, handoffs, reports, or transcripts;
- `~/.codex/auth.json`;
- API keys, tokens, passwords, `.env` files, or private keys.

Learning and orchestration store compact hashes, IDs, statuses, paths, aggregate metrics, and provenance — not raw task text or model responses.

See [`SECURITY.md`](SECURITY.md) and [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Development

```bash
pytest
mypy src/cxo
ruff check .
```

Final personal-use checkpoint: **115 tests passed** across **25 verified stages**.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Controlled benchmark evidence](docs/BENCHMARKS.md)
- [Capture workflow](docs/CAPTURE.md)
- [Learning model](docs/LEARNING.md)
- [Security and privacy](SECURITY.md)
- [Roadmap](docs/ROADMAP.md)

## Project status

The practical personal-use workflow is complete. The remaining roadmap is optional productisation: broader calibration, packaging, dashboards, MCP integrations, and community feedback.

## License

MIT — see [`LICENSE`](LICENSE).

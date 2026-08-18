# Phase 2 — Handoff

`cxo handoff` creates a compact Markdown handoff from a stored CXO stage.

## Why this exists

The handoff is the small, evidence-backed artifact that goes back to ChatGPT after a Codex stage. It preserves verified facts and leaves missing telemetry explicitly unknown instead of inventing values.

## Usage

Create a handoff for the most recently stored stage:

```bash
cxo handoff
```

Create one for a specific stage:

```bash
cxo handoff --stage case-study-b-audit
```

CXO writes both:

```text
.cxo/handoffs/<stage-id>.md
.cxo/handoffs/latest.md
```

Paste the contents of `latest.md` into ChatGPT for next-stage assessment.

## Current boundary

Version 0.2 renders already-structured stage evidence. Automatic ingestion of a fresh Codex final response, test output, Git diff, and telemetry is the next Phase-2 increment. This keeps the first implementation deterministic and easy to audit.

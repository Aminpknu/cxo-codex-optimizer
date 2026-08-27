# Architecture

```mermaid
flowchart TD
    A[Task file] --> B[cxo run]
    B --> C[Deterministic task signals]
    C --> D[P6 routing and safety floor]
    D --> E[P8 learned evidence]
    E --> F{Disposition}

    F -->|Known procedure| G[Deterministic ready]
    F -->|Low-risk local| H[Local available]
    F -->|Explicit opt-in| I[Ollama execution]
    F -->|Coding / Codex| J[PF2 compact preflight]

    J --> K[Manual Codex Desktop execution]
    I --> L[Verified local outcome]
    K --> M[Verified stage outcome]
    G --> N[Exact local procedure]

    L --> O[Telemetry]
    M --> O
    O --> P[Append-only learning snapshot]
    P --> E
```

## Design boundaries

1. Deterministic classification and safety policy run before learned evidence.
2. Learned preferences are advisory and cannot lower a safety floor.
3. Local execution is loopback-only and opt-in.
4. Normal orchestration never starts Codex automatically.
5. Controlled Codex execution exists only in the explicit benchmark harness.
6. Verified stage, local, and benchmark outcomes are authoritative learning sources; planning attempts are not outcomes.
7. Raw prompts, responses, transcripts, credentials, and private `.cxo` state stay out of Git and compact SQLite learning records.

## Persistence layers

- **Private `.cxo/` state:** prompts, preflights, handoffs, SQLite evidence, provider metadata, and benchmark artifacts.
- **Git:** source code and public synthetic examples only.
- **Stage evidence:** status, verification, changed files, Git commits, decisions, failures, and conservative telemetry.
- **Learning snapshots:** append-only aggregate profiles keyed by policy version and evidence hash.
- **Orchestration runs:** hashes, routes, dispositions, provider availability, paths, and outcome links—never raw task text.

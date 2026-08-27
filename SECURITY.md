# Security and privacy

CXO processes development history that may include source code, prompts, logs, Git metadata, and credentials accidentally printed by tools.

## Defaults

- `.cxo/` local state is ignored by Git.
- Third-party cloud providers are disabled by default.
- `cxo run` never invokes Codex or a cloud model automatically.
- Local model execution is loopback-only and explicit.
- Unknown usage data is never inferred or stored as observed fact.
- Learning remains advisory and cannot lower safety floors or enable providers.

## Never commit

- `~/.codex/auth.json`
- API keys, tokens, passwords, private keys, or `.env` files
- private Codex transcripts
- real `.cxo/cxo.sqlite` databases
- unreviewed reports containing proprietary source or personal data

## Reporting a vulnerability

Please use GitHub's private security-advisory workflow for this repository. Do not open a public issue containing credentials, private prompts, proprietary code, or exploit details.

Provider integrations must preserve the local-first boundary and include a secret-scan/redaction gate before third-party transmission.

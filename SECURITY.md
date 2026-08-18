# Security and privacy

CXO processes development history that may include source code, prompts, logs, Git metadata, and credentials accidentally printed by tools.

## Defaults

- `.cxo/` local state is ignored by Git.
- Third-party cloud providers are disabled by default.
- Unknown usage data is never inferred and stored as observed fact.
- Real Codex transcripts and authentication files must not be committed.

## Never commit

- `~/.codex/auth.json`
- API keys, tokens, passwords, private keys, or `.env` files
- private Codex transcripts
- real `.cxo/cxo.sqlite` databases
- unreviewed reports containing proprietary source or personal data

Future provider integrations must include a secret scan/redaction gate before third-party transmission.

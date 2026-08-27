# Public release workflow

The public repository intentionally excludes real `.cxo/` state. Only `.cxo/.gitkeep` is tracked.

## Before a release

```bash
git status --short
git ls-files .cxo
git grep -n -I -E "(gho_|ghp_|github_pat_|sk-[A-Za-z0-9]|BEGIN (RSA|OPENSSH|EC) PRIVATE KEY)"
pytest
mypy src/cxo
ruff check .
```

Expected:

- clean working tree;
- no tracked private `.cxo` artifacts;
- no secret-like values in tracked files;
- all quality gates pass.

## Publish

```bash
gh auth status
gh repo create Aminpknu/cxo-codex-optimizer --public --source=. --remote=origin --push
gh release create v0.3.0 --title "CXO v0.3.0" --notes-file CHANGELOG.md
```

## After publishing

Verify the remote commit, GitHub Actions, README rendering, license, topics and release notes. Enable secret scanning and push protection where available.

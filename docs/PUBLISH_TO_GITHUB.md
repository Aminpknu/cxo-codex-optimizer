# Publish CXO to GitHub

The public archive intentionally excludes real `.cxo/` state.

## Windows PowerShell

After extracting the public archive:

```powershell
git init -b main
git add .
git commit -m "Bootstrap CXO Phase 1 foundation"
gh auth login
gh repo create cxo-codex-optimizer --public --source=. --remote=origin --push
```

If Git asks for your identity, configure your normal GitHub name/email first.

## Before publishing

Confirm:

```powershell
git status
git check-ignore -v .cxo/cxo.sqlite
```

The `.cxo/` database, prompts, handoffs, and real baseline records must remain ignored.

## License

The repository currently leaves the software license unresolved. Choose and add a license before calling the project an official open-source release.

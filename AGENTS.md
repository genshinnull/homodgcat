# AGENTS.md

Verify changes against [.pre-commit-config.yaml](.pre-commit-config.yaml), [pyproject.toml](pyproject.toml), and [web/package.json](web/package.json) (check untracked directories directly or via `git add -N`).

- Never run `git checkout` or mutate upstream repos configured in `sources.json` (except `git pull --ff-only` when updating data).
- Pass `--json` to `homodgcat` CLI commands for structured output.
- Preserve all checks in [test_architecture.py](tests/test_architecture.py) and [architecture.test.ts](web/src/architecture.test.ts) (comments are banned).
- See [README.md](README.md) for overview, data sources, and domain terms.

# AGENTS.md

- Verify changes against [.pre-commit-config.yaml](.pre-commit-config.yaml), [pyproject.toml](pyproject.toml), and [web/package.json](web/package.json) (run checks directly or `git add -N` for untracked files).
- Preserve all checks in [test_architecture.py](tests/test_architecture.py) and [architecture.test.ts](web/src/architecture.test.ts) (comments and docstrings are banned).
- Never run `git checkout` or mutate upstream repos configured in `sources.json` (except `git pull --ff-only` when updating data).
- Pass `--json` to `homodgcat` CLI commands for structured output.
- See [README.md](README.md) for overview and data sources.

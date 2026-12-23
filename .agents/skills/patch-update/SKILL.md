---
name: patch-update
description: >-
  Runbook for updating upstream Genshin Impact REL and BETA data snapshots,
  tracked config files, README version metadata, Active Window compatibility
  cleanup, and compiled bundle artifacts in this repository. Use when updating
  REL or BETA game data, applying a REL hotfix or late Subtitle re-pin,
  retiring superseded BETA versions, or rebuilding and re-pinning
  config/manifest.sha256.
---

# Patch Data Update

Runbook for updating upstream data snapshots, tracked repository metadata, and Active Window maintenance.

## Guardrails

- Follow `AGENTS.md`: never mutate upstream repos configured in `sources.json` except `git pull --ff-only`, pass `--json` to `homodgcat` CLI commands, and preserve all repository verification checks.
- See `README.md` for source IDs (`rel-current`, `beta-primary`, `beta-readable`, and historical sources) and domain terms (`Active Window`, `Effective Latest`, `Text Source`).
- Keep scope strictly to upstream data sources and tracked repository files.
- Stop immediately and report to the user on any pull, `check`, `build bundle`, `pin`, `pack`, `inspect`, or test failure—do not patch pipeline or schema failures unprompted.
- Do not create a git commit without explicit user confirmation (honor an upfront `commit` instruction; otherwise offer to commit at the end of Step 6).

## Workflow

### 1. Pull Active Upstream Repos

1. Read `sources.json` to locate configured local paths for active git sources (`rel-current`, `beta-primary`, `beta-readable`).
2. Leave historical (`rel-legacy`) and directory-backed (`cbt3`) sources untouched.
3. For each configured active git source, run:

   ```bash
   git -C <repo-path> pull --ff-only
   ```

4. If any repo fails to fast-forward (diverged history, dirty working tree, or remote error), stop and report it rather than resetting or checking out commits.

### 2. Inspect Upstream Coverage & Local Bundle Freshness

1. Run `uv run homodgcat check --only sources --json` once to list `unmapped_commits` along with per-commit (`dirs_present`, `dirs_changed`) and latest upstream (`latest_dirs_present`, `latest_dirs_changed`) directory coverage across `TextMap`, `Readable`, `Subtitle`, `ExcelBinOutput`, `BinOutput`, or `CHS`/`EN`/`Readable` for `beta-readable`.
2. In parallel, check whether the local bundle and pin are stale relative to `HEAD`: inspect commits since the last `config/manifest.sha256` change (`git log -n 1 --oneline -- config/manifest.sha256` and `git diff --name-status <last-pin-sha>..HEAD -- src/homodgcat/ config/`) and run `uv run homodgcat inspect --no-verify --pin --json dist/bundle` and `dist/bundle.tar.zst` (compare `dist/bundle`'s build timestamp with `HEAD` if bundle-producing code changed).
3. Use read-only git commands (`git log`, `git diff --name-status`, `git ls-tree`) only if deeper upstream commit inspection is needed—never `git checkout`, and avoid `git diff --stat` on large JSON directories (`TextMap/`, `ExcelBinOutput/`).
4. Determine target `config/registry.json` updates:
   - **New `REL` patch**: add the new version under `rel-current`, and retire any `BETA` entries whose version is less than or equal to the new `latest_rel` (every remaining `beta-primary` version must be strictly greater than `latest_rel`).
   - **`REL` hotfix or late asset re-pin**: update the commit SHA of the existing `latest_rel` entry in `rel-current`.
   - **New `BETA` build**: add or update versions under `beta-primary`.
   - **`beta-readable` alignment**: map only versions present in `beta-primary` with matching commits; leave `beta-readable` commits empty (`{}`) or lagging if `beta-readable` has not caught up yet.
   - **Multi-commit versions**: a single patch may have hotfixes or non-data commits; verify the selected commit contains the intended game data.
5. Note any lagging or omitted upstream directories from `dirs_present` / `dirs_changed` (e.g., `Subtitle` present but unchanged in `rel-current`, or `beta-readable` behind `beta-primary`) so they are surfaced upfront.
6. **Code-only rebuild path**: if no `config/registry.json` updates are needed, stop and report if the local bundle and pin are already up to date; otherwise skip Steps 3–4 and proceed directly to Step 5 to rebuild, pin, pack, and verify.

### 3. Pre-Edit Confirmation Checkpoint

When proposing `config/registry.json` edits not already explicitly confirmed by the user, pause before editing tracked files or building and present:

- Proposed `config/registry.json` additions, re-pins, and retired `BETA` versions (version, commit SHA, commit subject).
- Any lagging or omitted upstream sources (e.g., `beta-readable` behind `beta-primary`, or unchanged `Subtitle/` in `rel-current`).
- Local bundle/pin staleness if bundle-producing code also changed since the last pin.

Proceed only after the user confirms.

### 4. Apply Config/Doc Updates, Run `check`, & Prune Obsolete Active-Window Code

1. Apply confirmed updates to `config/registry.json` and the latest indexed `REL` / `BETA` versions in `README.md`.
2. Validate sources, Active Window schemas, and Active Window `{REALNAME[ID(...)]}` substitutions:

   ```bash
   uv run homodgcat check --json
   ```

   - **Unmapped `REALNAME` IDs (`substitutions.ok` is `false`)**: pause and present each reported ID in `substitutions.unmapped_realnames` with proposed bilingual (`CHS`/`EN`) labels matching the style of existing entries in `config/substitutions.json`, backed by the reported sample strings (and any additional upstream context if needed). After user confirmation, update `config/substitutions.json` and re-run `uv run homodgcat check --json`.
   - **Source or schema failure (`sources.ok` or `schemas.ok` is `false`)**: stop immediately and report the full failure output. Routine obfuscated key rotations resolve automatically via Tier 1 heuristics, so schema failures indicate structural drift or a newly obfuscated `tier3` key (`uv run homodgcat check --only schemas -v --json` surfaces per-field tiers and diagnostics).
3. **Prune obsolete Active Window code (new `REL` patches only)**: when `previous_rel` advances on a new `REL` patch (skip on `REL` hotfixes and intra-series `BETA` bumps), audit **Active Window-scoped code only** for version-specific branches, fallbacks, or compatibility logic that only served versions now below `previous_rel`—do not remove compatibility logic needed by full-history text extraction over earlier archived versions.
   - If obsolete logic is found, pause and present the proposed deletions with evidence (why each piece is no longer needed in the current `Active Window`). After removing approved code, re-run `uv run homodgcat check --json` to confirm it still passes.
   - If no obsolete logic is found, proceed directly to Step 5.

### 5. Build, Pin, Pack, & Verify

1. Compile the self-contained bundle (`dist/bundle/`, including embedded `schemas/`; see `README.md` for memory requirements; `build bundle` also enforces `{REALNAME[ID(...)]}` coverage across all versions):

   ```bash
   uv run homodgcat build bundle --json
   ```

2. Review `effective_latest`, version anchors, `schema_files`, and headline counts from the build summary. Stop and report if anything looks anomalous. Note: when `beta-readable` lags at an earlier `BETA` version while `beta-primary` advances, the timeline carries that `BETA` snapshot forward, so `effective_latest.beta.readable` legitimately reports `latest_beta` with zero `BETA` `Readable` changelog deltas (only an empty `beta-readable: {}` falls back to `latest_rel`).
3. Pin `config/manifest.sha256`, pack `dist/bundle.tar.zst`, and verify both in one chained command (pass `--no-verify` on `dist/bundle` after a fresh local build; on `.tar.zst`, `--no-verify` checks only `manifest.json`, so omit `--no-verify` only when verifying the full compressed stream):

   ```bash
   uv run homodgcat pin --json && \
   uv run homodgcat pack --json && \
   uv run homodgcat inspect --no-verify --pin --json dist/bundle && \
   uv run homodgcat inspect --no-verify --pin --json dist/bundle.tar.zst
   ```

4. Confirm `ok` is `true` and `pin_status` is `"matched"` on both `inspect` outputs.

### 6. Run Repository Checks, Summarize, & Offer Commit

1. Run `uv run --no-sync pytest tests/test_architecture.py` (enforces `config/registry.json` integrity, `README.md` latest versions, and `config/manifest.sha256` formatting). If Python or web files were also edited (e.g. Step 4.3 pruning), run the corresponding `ruff`, `ty`, `pytest`, and `web/` checks per `AGENTS.md`.
2. Report a concise summary:
   - Modified tracked files
   - Active Window anchors and `effective_latest` per channel/source
   - Headline bundle counts and new `manifest_sha256`
   - Any obsolete Active Window code removed
   - Verification check results
3. If the user explicitly asked to commit upfront, stage the modified tracked files and create a conventional commit matching `.pre-commit-config.yaml`; otherwise stop without committing and ask whether to commit.

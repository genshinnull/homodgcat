---
name: patch-update
description: >-
  Runbook for updating upstream Genshin Impact REL and BETA data snapshots,
  tracked config files, README version metadata, Active Window compatibility
  cleanup, Excel glossary coverage, and compiled bundle artifacts in this
  repository. Use when updating REL or BETA game data, applying a REL hotfix
  or late Subtitle re-pin, retiring superseded BETA versions, or rebuilding
  and re-pinning config/manifest.sha256.
---

# Patch Data Update

Runbook for updating upstream data snapshots, tracked repository metadata, and Active Window maintenance.

## Guardrails

- Follow `AGENTS.md`: never mutate upstream repos configured in `sources.json` except `git pull --ff-only`, pass `--json` to `homodgcat` CLI commands, and preserve all repository verification checks.
- See `README.md` for source IDs (`rel-current`, `beta-primary`, `beta-readable`, and historical sources) and domain terms (`Active Window`, `Effective Latest`, `Text Source`).
- Keep scope strictly to upstream data sources and tracked repository files.
- Stop immediately and report to the user on any pull, `check`, `build`, `inspect`, or test failure—do not patch pipeline or schema failures unprompted.
- Do not create a git commit unless the user explicitly asks.

## Workflow

### 1. Pull Active Upstream Repos

1. Run `uv run homodgcat check --sources-only --json` (or read `sources.json`) to locate configured local paths for active git sources (`rel-current`, `beta-primary`, `beta-readable`).
2. Leave historical and directory-backed sources untouched.
3. For each configured active git source, run:

   ```bash
   git -C <repo-path> pull --ff-only
   ```

4. If any repo fails to fast-forward (diverged history, dirty working tree, or remote error), stop and report it rather than resetting or checking out commits.

### 2. Inspect Unmapped Commits, Coverage, & `REALNAME` IDs

1. Run `uv run homodgcat check --sources-only --json` to list `unmapped_commits` on each active source.
2. Inspect candidate commits with read-only git commands (`git log`, `git diff --stat`, `git ls-tree`)—never `git checkout`.
3. Determine target `config/registry.json` updates:
   - **New `REL` patch**: add the new version under `rel-current`, and retire any `BETA` entries whose version is less than or equal to the new `latest_rel` (every remaining `beta-primary` version must be strictly greater than `latest_rel`).
   - **`REL` hotfix or late asset re-pin**: update the commit SHA of the existing `latest_rel` entry in `rel-current`.
   - **New `BETA` build**: add or update versions under `beta-primary`.
   - **`beta-readable` alignment**: map only versions present in `beta-primary` with matching commits; leave `beta-readable` commits empty (`{}`) or lagging if `beta-readable` has not caught up yet.
   - **Multi-commit versions**: a single patch may have hotfixes or non-data commits; verify the selected commit contains the intended game data.
4. Check upstream directory coverage in the candidate commits: note whether `TextMap`, `Readable`, `Subtitle`, `ExcelBinOutput`, and `BinOutput` changed or carried over unchanged so lagging sources are surfaced upfront.
5. **Mandatory `REALNAME` ID check**: scan newly added or updated upstream text for `{REALNAME[ID(...)]}` placeholder IDs missing from `config/substitutions.json`. For each unmapped ID, propose bilingual (`CHS`/`EN`) labels matching the style of existing entries in `config/substitutions.json` and gather concrete upstream text or dialogue evidence justifying each label.

### 3. Pre-Build Confirmation Checkpoint

Pause before editing tracked files or building, and present:

- Proposed `config/registry.json` additions, re-pins, and retired `BETA` versions (version, commit SHA, commit subject).
- Any lagging or omitted upstream sources (e.g., `beta-readable` behind `beta-primary`, or unchanged `Subtitle/` in `rel-current`).
- Any new `REALNAME` IDs with proposed bilingual labels and supporting upstream evidence for review (or note explicitly that none appeared).

Proceed only after the user confirms.

### 4. Apply Config/Doc Updates, Run `check`, & Prune Obsolete Active-Window Code

1. Apply confirmed updates to `config/registry.json`, `config/substitutions.json` (if any), and the latest indexed `REL` / `BETA` versions in `README.md`.
2. Validate sources and Active Window schemas:

   ```bash
   uv run homodgcat check --json
   ```

   If `ok` is `false`, stop immediately and report the full failure output.
3. **Prune obsolete Active Window code**: whenever the `Active Window` (`previous_rel`, `latest_rel`, `latest_beta`) shifted, audit **Active Window-scoped code only** for version-specific branches, fallbacks, or compatibility logic that only served versions now outside the `Active Window`—do not remove compatibility logic needed by full-history text extraction over earlier archived versions.
   - If obsolete logic is found, pause and present the proposed deletions with evidence (why each piece is no longer needed in the current `Active Window`). After removing approved code, re-run `uv run homodgcat check --json` to confirm it still passes.
   - If no obsolete logic is found, proceed directly to Step 5.

### 5. Build, Pin Manifest, & Inspect

1. Build the bundle, archive, and schema artifacts (see `README.md` for memory requirements):

   ```bash
   uv run homodgcat build --json
   ```

2. Write the reported `manifest_sha256` to `config/manifest.sha256` with a single trailing newline.
3. Verify the built bundle against the pinned hash:

   ```bash
   uv run homodgcat inspect --json --manifest-sha256 "$(cat config/manifest.sha256)"
   ```

4. Confirm `ok` and `checksums_ok` are `true`, and `effective_latest`, version anchors, and headline counts are consistent with Step 2. Stop and report if anything fails or looks anomalous.

### 6. Mandatory Excel Glossary Sync & Post-Build Confirmation Checkpoint

1. Compare the web Excel glossary against the exact set of indexed Excel tables in the compiled bundle (across all active channels):
   - **New / uncovered tables**: following the naming conventions and style of existing glossary entries, propose bilingual labels (and aliases if used) for every uncovered table, backed by concrete evidence from the compiled bundle's localized rows or titles (noting provisional labels where beta text is incomplete).
   - **Unused entries**: identify glossary entries that no longer match any indexed Excel table in the compiled bundle for removal.
2. If any additions or removals are needed, pause and present both lists—including evidence for every proposed label—for user review.
3. Apply the approved glossary additions and removals (and update any glossary tests referencing removed entries).

### 7. Run Repository Checks & Summarize

1. Run repository verification checks per `AGENTS.md` covering all modified Python and web files.
2. Report a concise summary and stop without committing:
   - Modified tracked files
   - Active Window anchors and `effective_latest` per channel/source
   - Headline bundle counts and new `manifest_sha256`
   - Any obsolete Active Window code removed and Excel glossary additions/removals applied
   - Verification check results

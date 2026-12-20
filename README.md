# homodgcat

Compiles historical Genshin Impact game data into an immutable, read-only SQLite + Tantivy index for localized `CHS`/`EN` fuzzy and exact search, changelogs, dialogue browsing, and localized Excel diffs.

Latest indexed versions: `REL` `7.3` (from `0.9`) and `BETA` `7.3.50`.

## Quick Start

Requires Python 3.15+ and `uv`. Building or developing the web UI (`build web`, `dev`) also requires Node 26+ and `pnpm`. Compiling a bundle (`build bundle`) requires at least 8 GiB RAM.

```bash
uv sync

# Use the official pre-built bundle
uv run homodgcat fetch                                                 # download, verify pin, unpack to dist/bundle
uv run homodgcat unpack ARCHIVE [DEST]                                 # or unpack a local .tar.zst archive

# Or build a bundle from local upstream repos
cp sources.example.json sources.json                                   # gitignored; local read-only repo paths
uv run homodgcat check                                                 # read-only pre-build check (--only sources|schemas|substitutions)
uv run homodgcat build bundle                                          # writes dist/bundle/ (incl. schemas/)
uv run homodgcat inspect [BUNDLE] [--pin]                              # verify bundle dir or .tar.zst archive
uv run homodgcat pack [BUNDLE] [ARCHIVE]                               # pack bundle dir into .tar.zst
uv run homodgcat pin [BUNDLE]                                          # write manifest SHA-256 to config/manifest.sha256

# Serve or develop the web UI
uv run homodgcat build web                                             # build frontend assets into web/dist
uv run homodgcat serve [BUNDLE] [--pin]                                # serve built UI at http://127.0.0.1:8000 (pass --pin in prod)
uv run homodgcat dev [BUNDLE]                                          # Vite HMR + scoped Python reload (no build web needed)
uv run homodgcat --help                                                # list commands and options
```

For programmatic Python queries, open the unpacked bundle with `BundleSearcher` (`homodgcat.query`, exposing `.text`, `.dialogue`, and `.excel`) or query `dist/bundle/data.sqlite` directly:

```python
from pathlib import Path
from homodgcat.query import BundleSearcher, FuzzyQuery, SearchRequest

pin = Path("config/manifest.sha256").read_text(encoding="utf-8").strip()
with BundleSearcher("dist/bundle", manifest_sha256=pin) as searcher:
    res = searcher.text.search(SearchRequest(locale="EN", query=FuzzyQuery(text="Paimon")))
```

## Overview

```mermaid
flowchart LR
    subgraph build["Offline Build (cli)"]
        direction LR
        config --> sources --> schemas --> extract["text + dialogue"] --> pipeline
    end

    subgraph bundle["Bundle (immutable)"]
        direction TB
        sqlite["data.sqlite"]
        tantivy["tantivy/"]
        bundle_schemas["schemas/"]
        manifest["manifest.json"]
    end

    subgraph serve["Read-Only Serve"]
        direction LR
        searcher["BundleSearcher"] --> text_svc[".text"]
        searcher --> dialogue_svc[".dialogue"]
        searcher --> excel_svc[".excel"]
        text_svc & dialogue_svc & excel_svc --> web
    end

    build --> bundle --> serve
```

## Data Sources and Configuration

`config/registry.json` pins version commits; `sources.json` maps local read-only paths (`rel-current` required).

| Source                     | Scope                                                   | Example Upstream                                                                      |
| -------------------------- | ------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| `cbt3`                     | CBT3 `0.9`                                              | [GenshinBetasData](https://github.com/nairieberry/GenshinBetasData/tree/master)                   |
| `rel-legacy`               | `REL` `1.4`–`6.6`                                       | [AnimeGameData (`master`)](https://github.com/DimbreathBot/AnimeGameData/tree/master) |
| `rel-current` *(required)* | `REL` `6.7`+ (`previous_rel`, `latest_rel`)             | [AnimeGameData (`main`)](https://github.com/DimbreathBot/AnimeGameData/tree/main)     |
| `beta-primary`             | `BETA` `TextMap`, `ExcelBinOutput`, `BinOutput`, fallback `Readable` | [YuanShenResources](https://gitlab.com/GuraFoundation/YuanShenResources)              |
| `beta-readable`            | `BETA` `Readable` aligned to `beta-primary`             | [anime-book](https://gitlab.com/R4nggaa/anime-book)                                   |

`config/substitutions.json` supplies placeholder and fallback speaker text; `config/manifest.sha256` pins the official bundle verified by `fetch`/`unpack` by default and by `serve --pin`/`inspect --pin` (updated via `homodgcat pin`).

## Glossary

| Term | Meaning |
|---|---|
| **Active Window** | The manifest version anchors—`previous_rel` (`REL` diff baseline), `latest_rel` (current release and `BETA` Dialogue/Excel diff baseline), `latest_beta` (latest active `BETA`), and `previous_beta_base` (`BETA` Text changelog baseline for `TextMap` and `Readable`)—where schemas resolve over `previous_rel`, `latest_rel`, and `latest_beta`. |
| **Effective Latest** | Latest snapshot supplying a text source (`BETA` falls back to `latest_rel` for `Subtitle`, which beta omits). |
| **Text Source** | `TextMap` (hashed UI/item/dialogue strings), `Readable` (books/lore), or `Subtitle` (cutscene `.srt`/`.txt`). |
| **Distinct Text / Text Record** | Normalized display value (`value_first_seen`) vs. specific key-value attachment (`pair_first_seen`, version spans), so unchanged strings reassigned a new numeric `TextMap` hash across patches keep their original debut version. |
| **Reference Kind** | Disjoint latest-channel `TextMap` classification for filtering search hits by usage, assigned by precedence `dialogue` > `excel` > `none`. |
| **Localized Excel** | On-demand canonical JSON view of an Excel table paired with structured per-line `TextMap` annotations (with optional secondary locale). |
| **Bounded Collection / Unbounded Pool** | Bounded collections—hierarchical `quest` trees (with optional cutscene subtitles) and flat `anecdote`/`activity_talk` conversation lists, indexed by `chapter`, `activity`, and `quest_tag` groupings—vs. unbounded pools browsed by page or centered window: unassociated NPC/world talks (`talk_type:*`), standalone dialogue graphs (`global_dialog`), and on-screen reminders (`reminder`). |
| **3-Signal Speaker Model** | Per-line attribution separating primary speaker, override speaker (e.g. `？？？`), and speaker title. |

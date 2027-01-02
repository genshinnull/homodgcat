# HomoDGCat

Source for [homodgcat.wiki](https://homodgcat.wiki) — compiles Genshin Impact game data into an immutable, read-only SQLite + Tantivy bundle for `CHS`/`EN` text search and history, dialogue browsing, and localized Excel tables, with `REL`/`BETA` patch changelogs and diffs across all three.

Latest indexed versions: `REL` `7.3` (from `0.9`) and `BETA` `7.3.52`.

## Quick Start

Requires Python 3.15+ and `uv`. Running or developing the web UI (`build web`, `dev`) also requires Node 26+ and `pnpm` (`web/dist` is built locally). Compiling a bundle (`build bundle`) requires at least 8 GiB RAM.

```bash
uv sync

# Fetch the official pre-built bundle
uv run homodgcat fetch                                                 # download from storage.homodgcat.wiki, verify pin, unpack to dist/bundle
uv run homodgcat unpack ARCHIVE [DEST]                                 # or unpack a local .tar.zst archive

# Serve or develop the web UI
uv run homodgcat build web                                             # build frontend assets into web/dist
uv run homodgcat serve [BUNDLE] [--pin]                                # serve built UI at http://127.0.0.1:8000 (pass --pin in prod)
uv run homodgcat dev [BUNDLE]                                          # Vite HMR + scoped Python reload (no build web needed)

# Update an existing checkout
git pull --ff-only
uv sync
uv run homodgcat fetch --overwrite                                     # update dist/bundle if pin changed (no-op if current)
uv run homodgcat build web                                             # syncs web/node_modules if lockfile changed, then rebuilds web/dist

# Or build a bundle from local upstream repos
cp sources.example.json sources.json                                   # gitignored; local read-only repo paths
uv run homodgcat check                                                 # read-only pre-build check (--only sources|schemas|substitutions)
uv run homodgcat build bundle                                          # writes dist/bundle/ (incl. schemas/)
uv run homodgcat inspect [BUNDLE] [--pin]                              # verify bundle dir or .tar.zst archive
uv run homodgcat pack [BUNDLE] [ARCHIVE]                               # pack bundle dir into .tar.zst
uv run homodgcat pin [BUNDLE]                                          # write manifest SHA-256 to config/manifest.sha256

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

```text
┌───────────────────────────┐    ┌────────────────────┐    ┌──────────────────────────┐
│ Offline Build             │    │ Bundle (immutable) │    │ Read-Only Serve          │
│                           │    │                    │    │                          │
│ config ─> sources         │    │  data.sqlite       │    │ BundleSearcher           │
│        ─> schemas         ├───>│  tantivy/          ├───>│  ├─ .text     ─┐         │
│        ─> text + dialogue │    │  schemas/          │    │  ├─ .dialogue ─┼─> web   │
│        ─> pipeline        │    │  manifest.json     │    │  └─ .excel    ─┘         │
└───────────────────────────┘    └────────────────────┘    └──────────────────────────┘
```

## Data Sources and Configuration

`config/registry.json` pins version commits; `sources.json` maps local read-only paths (`rel-current` required).

| Source                     | Scope                                                                | Example Upstream                                                                      |
| -------------------------- | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------- |
| `cbt3`                     | CBT3 `0.9`                                                           | [GenshinBetasData](https://github.com/nairieberry/GenshinBetasData/tree/master)       |
| `rel-legacy`               | `REL` `1.4`–`6.6`                                                    | [AnimeGameData (`master`)](https://github.com/DimbreathBot/AnimeGameData/tree/master) |
| `rel-current` *(required)* | `REL` `6.7`+                                                         | [AnimeGameData (`main`)](https://github.com/DimbreathBot/AnimeGameData/tree/main)     |
| `beta-primary`             | `BETA` `TextMap`, `ExcelBinOutput`, `BinOutput`, fallback `Readable` | [YuanShenResources](https://gitlab.com/GuraFoundation/YuanShenResources)              |
| `beta-readable`            | `BETA` `Readable` aligned to `beta-primary`                          | [anime-book](https://gitlab.com/R4nggaa/anime-book)                                   |

`config/substitutions.json` supplies placeholder and fallback speaker text; `config/manifest.sha256` pins the official bundle verified by `fetch`/`unpack` by default and by `serve --pin`/`inspect --pin` (updated via `homodgcat pin`).

## Disclaimer

HomoDGCat is not HomDGCat Wiki and is not affiliated with HoYoverse. Source code is [MIT](LICENSE)-licensed; all game text belongs to its respective copyright holders.

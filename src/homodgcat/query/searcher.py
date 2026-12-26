from __future__ import annotations

from pathlib import Path
from typing import override

import tantivy

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.bundle.manifest import read_manifest_with_sha256, verify_bundle_checksums
from homodgcat.core.types import LOCALES, CloseableMixin, Locale
from homodgcat.query import models as m
from homodgcat.query._sql import DEFAULT_QUERY_LIMITS
from homodgcat.query.dialogue import DialogueService
from homodgcat.query.excel import ExcelService
from homodgcat.query.text import TextService


class BundleSearcher(CloseableMixin):
    def __init__(
        self,
        bundle_dir: str | Path,
        *,
        manifest_sha256: str | None,
        verify_checksums: bool = False,
        limits: m.QueryLimits = DEFAULT_QUERY_LIMITS,
    ) -> None:
        self.limits, bdir = limits, Path(bundle_dir).resolve()
        self.bundle_dir = bdir
        self.manifest, self.manifest_sha256 = read_manifest_with_sha256(
            bdir, expected_manifest_sha256=manifest_sha256
        )
        if verify_checksums and (errs := verify_bundle_checksums(bdir, self.manifest)):
            raise ValueError(f"Bundle checksum verification failed: {'; '.join(errs[:5])}")
        self._conn = SqliteConnectionPool(bdir / bm.SQLITE_FILENAME)
        try:
            tdir = bdir / bm.TANTIVY_DIRNAME
            self._indexes: dict[Locale, tantivy.Index] = {
                loc: tantivy.Index.open(str(tdir / loc.lower())) for loc in LOCALES
            }
            c, man = self._conn, self.manifest
            self.text = TextService(c, self._indexes, man.latest_beta is not None, limits)
            self.dialogue = DialogueService(c, man, limits)
            self.excel = ExcelService(c, man, self.text, limits)
        except Exception:
            self._conn.close()
            raise

    @override
    def close(self) -> None:
        self.excel.clear_cache()
        self._indexes.clear()
        self._conn.close()

from __future__ import annotations

from pathlib import Path
from typing import override

import tantivy

from homodgcat.bundle.connection import SqliteConnectionPool
from homodgcat.bundle.manifest import read_manifest_with_sha256, verify_bundle_checksums
from homodgcat.bundle.models import SQLITE_FILENAME, TANTIVY_DIRNAME, Manifest
from homodgcat.core.types import LOCALES, CloseableMixin, Locale
from homodgcat.query import _validation
from homodgcat.query import models as m
from homodgcat.query.autocomplete import AutocompleteService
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
        limits: m.QueryLimits = _validation.DEFAULT_QUERY_LIMITS,
    ) -> None:
        self._limits, self._bundle_dir = limits, Path(bundle_dir).resolve()
        self._manifest, self._manifest_sha256 = read_manifest_with_sha256(
            self._bundle_dir, expected_manifest_sha256=manifest_sha256
        )
        if verify_checksums and (
            errors := verify_bundle_checksums(self._bundle_dir, self._manifest)
        ):
            raise ValueError(f"Bundle checksum verification failed: {'; '.join(errors[:5])}")
        has_beta = self._manifest.latest_beta is not None
        self._conn = SqliteConnectionPool(self._bundle_dir / SQLITE_FILENAME)
        try:
            autocomplete = AutocompleteService(self._conn, limits=limits)
            self._indexes: dict[Locale, tantivy.Index] = {
                locale: tantivy.Index.open(str(self._bundle_dir / TANTIVY_DIRNAME / locale.lower()))
                for locale in LOCALES
            }
            self._text = TextService(
                db_conn=self._conn,
                indexes=self._indexes,
                version_labels=self._conn.version_labels,
                version_spans=self._conn.version_spans,
                has_beta=has_beta,
                limits=limits,
            )
            self._dialogue = DialogueService(
                db_conn=self._conn,
                autocomplete=autocomplete,
                manifest=self._manifest,
                has_beta=has_beta,
                limits=limits,
            )
            self._excel = ExcelService(
                db_conn=self._conn,
                autocomplete=autocomplete,
                manifest=self._manifest,
                has_beta=has_beta,
                version_labels=self._conn.version_labels,
                text_service=self._text,
                limits=limits,
            )
        except Exception:
            self._conn.close()
            raise

    @property
    def bundle_dir(self) -> Path:
        return self._bundle_dir

    @property
    def manifest(self) -> Manifest:
        return self._manifest

    @property
    def manifest_sha256(self) -> str:
        return self._manifest_sha256

    @property
    def limits(self) -> m.QueryLimits:
        return self._limits

    @property
    def text(self) -> TextService:
        return self._text

    @property
    def dialogue(self) -> DialogueService:
        return self._dialogue

    @property
    def excel(self) -> ExcelService:
        return self._excel

    @override
    def close(self) -> None:
        self._excel.clear_cache()
        self._indexes.clear()
        self._conn.close()

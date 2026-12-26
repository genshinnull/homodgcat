from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

import msgspec

from homodgcat.bundle import models as bundle_models
from homodgcat.core.ruby import RubyAnnotation
from homodgcat.core.types import Locale, TextSource


class TextBootData(msgspec.Struct, kw_only=True, frozen=True):
    valid_hash_ints: tuple[int, ...]
    manual_textmap: dict[Locale, dict[str, str]]
    title_textmaps: dict[Locale, dict[str, str]]


class TextBootDataLike(Protocol):
    @property
    def valid_hash_ints(self) -> Sequence[int]: ...
    @property
    def manual_textmap(self) -> Mapping[Locale, Mapping[str, str]]: ...
    @property
    def title_textmaps(self) -> Mapping[Locale, Mapping[str, str]]: ...


class NormalizedText(msgspec.Struct, kw_only=True, frozen=True):
    text: str
    rubies: tuple[RubyAnnotation, ...] = ()
    ruby_json: str = ""


class TextPipelineResult(msgspec.Struct, kw_only=True, frozen=True):
    versions: list[bundle_models.VersionRow]
    distinct_texts: list[bundle_models.DistinctTextRow]
    text_records: list[bundle_models.TextRecordRow]
    readable_titles: list[bundle_models.ReadableTitleRow]
    excel_files: list[bundle_models.ExcelFileRow]
    excel_refs: list[bundle_models.ExcelRefRow]
    excel_file_contents: list[bundle_models.ExcelFileContentRow] = msgspec.field(
        default_factory=list
    )
    excel_diffs: list[bundle_models.ExcelDiffRow] = msgspec.field(default_factory=list)
    changelog_entries: list[bundle_models.ChangelogEntryRow]
    latest_rel_code: int | None
    previous_rel_code: int | None
    latest_beta_code: int | None
    previous_beta_base_code: int | None
    effective_latest_rel: dict[TextSource, int | None]
    effective_latest_beta: dict[TextSource, int | None]
    latest_rel_textmap_doc_ids: dict[Locale, dict[str, int]] | None = None
    latest_rel_subtitle_doc_ids: dict[Locale, dict[str, int]] | None = None
    latest_beta_textmap_doc_ids: dict[Locale, dict[str, int]] | None = None
    latest_beta_subtitle_doc_ids: dict[Locale, dict[str, int]] | None = None
    previous_rel_textmap_doc_ids: dict[Locale, dict[str, int]] | None = None

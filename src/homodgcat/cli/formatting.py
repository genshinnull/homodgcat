from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from homodgcat.bundle import models
from homodgcat.core.types import CHANNELS, LOCALES, Channel
from homodgcat.pipeline.checks import SubstitutionCheckReport
from homodgcat.schemas.models import SchemaCheckReport
from homodgcat.sources.checker import SourceCheckReport

type PinStatus = Literal["matched", "mismatch", "unpinned", "invalid"]


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024.0:
            return f"{value:.2f} {unit}" if unit != "B" else f"{size:,} B"
        value /= 1024.0
    return f"{value:.2f} GiB"


def format_counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{key}={value:,}" for key, value in counts.items())


def serialize_manifest(bundle_manifest: models.Manifest, *, verbose: bool) -> object:
    if verbose:
        return bundle_manifest
    return {
        "built_at_utc": bundle_manifest.built_at_utc,
        "latest_rel": bundle_manifest.latest_rel,
        "previous_rel": bundle_manifest.previous_rel,
        "latest_beta": bundle_manifest.latest_beta,
        "previous_beta_base": bundle_manifest.previous_beta_base,
        "effective_latest": bundle_manifest.effective_latest,
        "file_count": len(bundle_manifest.sha256),
    }


def _format_anchors(bundle_manifest: models.Manifest) -> str:
    parts = [
        f"latest_rel={bundle_manifest.latest_rel or '-'}",
        f"previous_rel={bundle_manifest.previous_rel or '-'}",
    ]
    if bundle_manifest.latest_beta is not None or bundle_manifest.previous_beta_base is not None:
        parts.append(f"latest_beta={bundle_manifest.latest_beta or '-'}")
        parts.append(f"previous_beta_base={bundle_manifest.previous_beta_base or '-'}")
    return ", ".join(parts)


def _format_version_breakdown(
    versions: list[models.VersionRow], counts: models.BundleCounts | None
) -> str | None:
    if versions:
        rel_count = sum(1 for row in versions if row.channel == "REL")
        beta_count = sum(1 for row in versions if row.channel == "BETA")
        return f"{len(versions)} ({rel_count} REL, {beta_count} BETA)"
    if counts is not None:
        return f"{counts.versions}"
    return None


def _format_effective_latest(bundle_manifest: models.Manifest) -> list[str]:
    lines: list[str] = []
    for label, channel_versions in (
        ("effective_latest.rel: ", bundle_manifest.effective_latest.rel),
        ("effective_latest.beta:", bundle_manifest.effective_latest.beta),
    ):
        if channel_versions is not None:
            lines.append(
                f"  {label} textmap={channel_versions.textmap or '-'} "
                f"readable={channel_versions.readable or '-'} "
                f"subtitle={channel_versions.subtitle or '-'} "
                f"dialogue={channel_versions.dialogue or '-'}"
            )
    return lines


def _format_schema_files(schema_files: list[str]) -> str | None:
    if not schema_files:
        return None
    noun = "file" if len(schema_files) == 1 else "files"
    return f"{len(schema_files)} {noun} ({', '.join(schema_files)})"


def _format_text_changelog(
    changelog: Mapping[str, Mapping[str, Mapping[str, Mapping[str, models.ChangelogCountPair]]]],
    *,
    verbose: bool,
) -> list[str]:
    if not changelog:
        return []
    channel_parts: list[str] = []
    verbose_lines: list[str] = []
    for channel in CHANNELS:
        by_locale = changelog.get(channel)
        if not by_locale:
            continue
        locale_parts: list[str] = []
        for locale in LOCALES:
            by_source = by_locale.get(locale)
            if not by_source:
                continue
            added = 0
            modified = 0
            for by_kind in by_source.values():
                if (pair := by_kind.get("added")) is not None:
                    added += pair.keys
                if (pair := by_kind.get("modified")) is not None:
                    modified += pair.keys
            locale_parts.append(f"{locale}(+{added:,}/~{modified:,})")
            if verbose:
                source_parts = [
                    f"{src}("
                    + ", ".join(
                        f"{kind}={pair.groups:,}g/{pair.keys:,}k"
                        for kind, pair in sorted(by_kind.items())
                    )
                    + ")"
                    for src, by_kind in sorted(by_source.items())
                ]
                verbose_lines.append(f"    {channel}.{locale}: {'; '.join(source_parts)}")
        if locale_parts:
            channel_parts.append(f"{channel}: {', '.join(locale_parts)}")
    if not channel_parts:
        return []
    lines = [f"  changelog.text:  {' | '.join(channel_parts)}"]
    lines.extend(verbose_lines)
    return lines


def _format_excel_changelog(
    excel_changelogs: Mapping[str, Mapping[str, Mapping[str, int]]] | None,
) -> str | None:
    if not excel_changelogs:
        return None
    channel_parts: list[str] = []
    for channel in CHANNELS:
        by_locale = excel_changelogs.get(channel)
        if not by_locale:
            continue
        locale_parts: list[str] = []
        for locale in LOCALES:
            by_kind = by_locale.get(locale)
            if not by_kind:
                continue
            added = by_kind.get("added", 0)
            modified = by_kind.get("modified", 0)
            locale_parts.append(f"{locale}(+{added:,}/~{modified:,})")
        if locale_parts:
            channel_parts.append(f"{channel}: {', '.join(locale_parts)}")
    return f"  changelog.excel: {' | '.join(channel_parts)}" if channel_parts else None


def _format_dialogue_counts(
    dialogue_by_channel: Mapping[Channel, models.DialogueCounts] | None,
    *,
    verbose: bool,
) -> list[str]:
    if not dialogue_by_channel:
        return []
    lines: list[str] = []
    for channel in CHANNELS:
        dialogue_counts = dialogue_by_channel.get(channel)
        if dialogue_counts is None:
            continue
        label = f"  dialogue.{channel.lower()}:".ljust(19)
        line_noun = "line" if dialogue_counts.redacted_lines == 1 else "lines"
        redacted_part = (
            f", redacted={dialogue_counts.redacted_collections:,} "
            f"({dialogue_counts.redacted_lines:,} {line_noun})"
            if dialogue_counts.redacted_collections or dialogue_counts.redacted_lines
            else ""
        )
        if verbose:
            lines.append(
                f"{label}collections={dialogue_counts.collections:,}, "
                f"chapters={dialogue_counts.chapters:,}, "
                f"quests={dialogue_counts.quests:,}, subquests={dialogue_counts.subquests:,}, "
                f"subtitles={dialogue_counts.quest_subtitles:,}, "
                f"conversations={dialogue_counts.conversations:,}, "
                f"lines={dialogue_counts.lines:,}, speakers={dialogue_counts.speakers:,}, "
                f"activities={dialogue_counts.activities:,}, "
                f"changelog_collections={dialogue_counts.changelog_collections:,}, "
                f"changelog_speakers={dialogue_counts.changelog_speakers:,}"
                f"{redacted_part}"
            )
            if dialogue_counts.collections_by_kind:
                lines.append(
                    f"    by_kind:       {format_counts(dialogue_counts.collections_by_kind)}"
                )
        else:
            lines.append(
                f"{label}collections={dialogue_counts.collections:,}, "
                f"quests={dialogue_counts.quests:,}, "
                f"lines={dialogue_counts.lines:,}, "
                f"speakers={dialogue_counts.speakers:,}, "
                f"changelog={dialogue_counts.changelog_collections:,}"
                f"{redacted_part}"
            )
    return lines


def _format_pin_suffix(pin_status: PinStatus | None) -> str:
    if pin_status is None:
        return ""
    return f" (pin: {pin_status})"


def _format_checksum_status(
    checksums_ok: bool | None,
    file_count: int,
) -> str:
    if checksums_ok is None:
        return "skipped"
    if checksums_ok:
        return f"OK ({file_count} files verified)"
    return "FAILED"


def format_bundle_report(
    report: models.BundleInspectReport,
    *,
    header: str = "Bundle",
    pin_status: PinStatus | None = None,
    include_checksums: bool = True,
    verbose: bool = False,
) -> str:
    bundle_manifest = report.manifest
    counts = report.counts
    lines = [
        f"{header}: {report.bundle_dir}",
        f"  manifest_sha256: {report.manifest_sha256}{_format_pin_suffix(pin_status)}",
        f"  built_at_utc:    {bundle_manifest.built_at_utc}",
        f"  anchors:         {_format_anchors(bundle_manifest)}",
    ]
    if version_desc := _format_version_breakdown(report.versions, counts):
        lines.append(f"  versions:        {version_desc}")
    lines.extend(_format_effective_latest(bundle_manifest))
    if schema_desc := _format_schema_files(report.schema_files):
        lines.append(f"  schemas:         {schema_desc}")
    if counts is not None:
        locale_summary = format_counts(counts.distinct_texts_by_locale)
        lines.append(
            f"  texts:           distinct={counts.distinct_texts:,}"
            f"{f' ({locale_summary})' if locale_summary else ''}, "
            f"records={counts.text_records:,}, "
            f"readable_titles={counts.readable_titles:,}"
        )
        lines.append(
            f"  excel:           files={counts.excel_files:,}, text_refs={counts.text_excel_refs:,}"
        )
        lines.extend(_format_text_changelog(counts.changelog, verbose=verbose))
        if excel_cl := _format_excel_changelog(counts.excel_changelogs):
            lines.append(excel_cl)
        lines.extend(_format_dialogue_counts(counts.dialogue, verbose=verbose))
    if verbose:
        size_parts = [
            f"sqlite={format_bytes(report.sqlite_size_bytes)}",
            f"tantivy_chs={format_bytes(report.tantivy_chs_size_bytes)}",
            f"tantivy_en={format_bytes(report.tantivy_en_size_bytes)}",
        ]
    else:
        tantivy_total = report.tantivy_chs_size_bytes + report.tantivy_en_size_bytes
        size_parts = [
            f"sqlite={format_bytes(report.sqlite_size_bytes)}",
            f"tantivy={format_bytes(tantivy_total)}",
        ]
    if report.schemas_size_bytes > 0:
        size_parts.append(f"schemas={format_bytes(report.schemas_size_bytes)}")
    lines.append(
        f"  sizes:           total={format_bytes(report.total_size_bytes)} "
        f"({', '.join(size_parts)})"
    )
    if include_checksums:
        lines.append(
            "  checksums:       "
            f"{_format_checksum_status(report.checksums_ok, len(bundle_manifest.sha256))}"
        )
        lines.extend(f"    - {error}" for error in report.checksum_errors)
    return "\n".join(lines)


def serialize_bundle_report(
    report: models.BundleInspectReport,
    *,
    ok: bool,
    pin_status: PinStatus,
    pinned_sha256: str | None,
    include_checksums: bool = True,
    verbose: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "ok": ok,
        "bundle_dir": report.bundle_dir,
        "manifest": serialize_manifest(report.manifest, verbose=verbose),
        "manifest_sha256": report.manifest_sha256,
        "pin_status": pin_status,
        "pinned_sha256": pinned_sha256,
        "schema_files": report.schema_files,
        "counts": report.counts,
        "total_size_bytes": report.total_size_bytes,
        "sqlite_size_bytes": report.sqlite_size_bytes,
        "tantivy_chs_size_bytes": report.tantivy_chs_size_bytes,
        "tantivy_en_size_bytes": report.tantivy_en_size_bytes,
        "schemas_size_bytes": report.schemas_size_bytes,
    }
    if include_checksums:
        payload["checksums_ok"] = report.checksums_ok
        payload["checksum_errors"] = report.checksum_errors
    if verbose:
        payload["versions"] = report.versions
    return payload


def format_archive_report(
    report: models.ArchiveInspectReport,
    *,
    pin_status: PinStatus | None = None,
) -> str:
    bundle_manifest = report.manifest
    lines = [
        f"Archive: {report.archive_path}",
        f"  manifest_sha256: {report.manifest_sha256}{_format_pin_suffix(pin_status)}",
        f"  built_at_utc:    {bundle_manifest.built_at_utc}",
        f"  anchors:         {_format_anchors(bundle_manifest)}",
        *_format_effective_latest(bundle_manifest),
    ]
    if schema_desc := _format_schema_files(report.schema_files):
        lines.append(f"  schemas:         {schema_desc}")
    lines.extend(
        [
            f"  size:            {format_bytes(report.archive_size_bytes)}",
            (
                "  checksums:       "
                f"{_format_checksum_status(report.checksums_ok, len(bundle_manifest.sha256))}"
            ),
            *(f"    - {error}" for error in report.checksum_errors),
        ]
    )
    return "\n".join(lines)


def serialize_archive_report(
    report: models.ArchiveInspectReport,
    *,
    ok: bool,
    pin_status: PinStatus,
    pinned_sha256: str | None,
    verbose: bool = False,
) -> dict[str, object]:
    return {
        "ok": ok,
        "archive_path": report.archive_path,
        "manifest": serialize_manifest(report.manifest, verbose=verbose),
        "manifest_sha256": report.manifest_sha256,
        "pin_status": pin_status,
        "pinned_sha256": pinned_sha256,
        "schema_files": report.schema_files,
        "archive_size_bytes": report.archive_size_bytes,
        "checksums_ok": report.checksums_ok,
        "checksum_errors": report.checksum_errors,
    }


def format_check_report(
    *,
    source_report: SourceCheckReport | None,
    schema_report: SchemaCheckReport | None,
    substitution_report: SubstitutionCheckReport | None,
    sources_name: str,
    verbose: bool = False,
) -> str:
    lines: list[str] = []
    if source_report is not None:
        anchor_parts = [
            f"latest_rel={source_report.latest_rel or '-'}",
            f"previous_rel={source_report.previous_rel or '-'}",
        ]
        if source_report.latest_beta is not None:
            anchor_parts.append(f"latest_beta={source_report.latest_beta}")
            anchor_parts.append(f"previous_beta_base={source_report.previous_beta_base or '-'}")
        lines.append(
            f"Versions: {source_report.distinct_versions} distinct "
            f"({source_report.rel_versions} REL, {source_report.beta_versions} BETA) "
            f"| {', '.join(anchor_parts)}"
        )
        for source in source_report.sources:
            role_tags = [source.kind, source.channel]
            if source.supplementary:
                role_tags.append("supplementary")
            lines.append(
                f"[{'OK' if source.ok else 'FAIL'}] {source.id} "
                f"({', '.join(role_tags)}) "
                f"mapped={source.mapped_count} latest={source.latest_mapped_version or '-'}"
            )
            lines.extend(f"  ERROR: {error}" for error in source.errors)
            if unmapped := source.unmapped_commits:
                shown = unmapped if verbose else unmapped[:5]
                lines.append(f"  INFO: {len(unmapped)} newer unmapped commit(s) on HEAD:")
                for commit in shown:
                    changed_tag = (
                        f" [changed: {', '.join(commit.dirs_changed)}]"
                        if commit.dirs_changed
                        else ""
                    )
                    lines.append(f"    {commit.sha} {commit.date} {commit.subject}{changed_tag}")
                if (remaining := len(unmapped) - len(shown)) > 0:
                    lines.append(
                        f"    ... and {remaining} more (re-run with -v or --json for full list)"
                    )
        lines.extend(
            f"[SKIP] {source_id} (not configured or disabled in {sources_name})"
            for source_id in source_report.unconfigured
        )
    if schema_report is not None:
        for snapshot in schema_report.snapshots:
            mapping_tag = (
                f" (mapping {snapshot.mapping_version})"
                if snapshot.mapping_version != snapshot.snapshot_version
                else ""
            )
            tier_summary = format_counts(snapshot.tiers) if verbose else ""
            detail = (
                f"{snapshot.tables} tables, {snapshot.fields} fields"
                f"{f' ({tier_summary})' if tier_summary else ''}"
                if snapshot.ok
                else (snapshot.error or "unknown schema error")
            )
            lines.append(
                f"[{'OK' if snapshot.ok else 'FAIL'}] schema {snapshot.snapshot_version}"
                f"{mapping_tag}: {detail}"
            )
    if substitution_report is not None:
        checked_desc = ", ".join(substitution_report.checked_versions)
        if substitution_report.ok:
            lines.append(
                f"[OK] substitutions (active latest: {checked_desc}): 0 unmapped REALNAME IDs"
            )
        else:
            lines.append(
                f"[FAIL] substitutions (active latest: {checked_desc}): "
                f"{len(substitution_report.unmapped_realnames)} unmapped REALNAME ID(s)"
            )
            for item in substitution_report.unmapped_realnames:
                lines.append(f"  REALNAME ID {item.id}: {item.count} occurrence(s)")
                for sample in item.samples:
                    lines.append(
                        f"    [{sample.version} {sample.locale} {sample.source} {sample.key}] "
                        f"{sample.text}"
                    )
    return "\n".join(lines)

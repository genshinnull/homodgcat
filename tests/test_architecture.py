from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
import sqlite3
import subprocess
import tokenize
import tomllib
import types
import typing
from pathlib import Path

import msgspec

import homodgcat
from homodgcat import query as public_query
from homodgcat.config.loader import load_manifest_pin, load_registry, load_substitutions
from homodgcat.config.models import BETA_READABLE_SOURCE_ID, REL_CURRENT_SOURCE_ID
from homodgcat.core.types import LOCALES
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL
from homodgcat.query import (
    BundleSearcher,
    DialogueService,
    ExcelService,
    TextFilterBase,
    TextService,
)
from homodgcat.query import models as query_models

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src" / "homodgcat"
TESTS_ROOT = REPO_ROOT / "tests"
CONFIG_ROOT = REPO_ROOT / "config"

PACKAGE_ALLOWED_IMPORTS: dict[str, frozenset[str]] = {
    "core": frozenset({"core"}),
    "config": frozenset({"core", "config"}),
    "bundle": frozenset({"core", "bundle"}),
    "sources": frozenset({"core", "config", "sources"}),
    "schemas": frozenset({"core", "sources", "schemas"}),
    "text": frozenset({"core", "bundle", "config", "schemas", "sources", "text"}),
    "dialogue": frozenset({"core", "bundle", "config", "schemas", "sources", "text", "dialogue"}),
    "pipeline": frozenset(
        {"core", "bundle", "config", "schemas", "sources", "text", "dialogue", "pipeline"}
    ),
    "query": frozenset({"core", "bundle", "query"}),
    "cli": frozenset({"core", "bundle", "config", "schemas", "sources", "pipeline", "web", "cli"}),
    "web": frozenset({"core", "config", "bundle", "query", "web"}),
}

CHECKED_IN_MARKDOWN_ALLOWLIST: frozenset[str] = frozenset(
    {
        "AGENTS.md",
        "README.md",
        ".agents/skills/patch-update/SKILL.md",
    }
)

ALLOWED_NONEMPTY_INITS: frozenset[str] = frozenset(
    {
        "src/homodgcat/__init__.py",
        "src/homodgcat/cli/__init__.py",
        "src/homodgcat/query/__init__.py",
    }
)

_CREATE_INDEX_RE = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)
_INDEXED_BY_RE = re.compile(r"\bINDEXED\s+BY\s+([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)
_README_REL_VER_RE = re.compile(r"`?\bREL`?\s+`([^`]+)`")
_README_BETA_VER_RE = re.compile(r"`?\bBETA`?\s+`([^`]+)`")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_README_SOURCE_ID_RE = re.compile(r"^\|\s*`([^`]+)`(?:\s*\*[^|]*\*)?\s*\|", re.MULTILINE)
_SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PRIVATE_SNAKE_CASE_RE = re.compile(r"^_?[a-z][a-z0-9_]*$")
_UPPER_SNAKE_RE = re.compile(r"^_?[A-Z][A-Z0-9_]+$")
_WITHOUT_ROWID_RE = re.compile(r"\bWITHOUT\s+ROWID\b", re.IGNORECASE)
_BINARY_ASSET_SUFFIXES: frozenset[str] = frozenset({".png", ".ico"})
_HARDCODED_PATH_RE = re.compile(
    "|".join(
        (
            "/" + "Users/",
            "/" + "home/",
            r"(?:^|[^A-Za-z0-9_])[A-Za-z]:" + r"[\\/]",
        )
    )
)
_FORBIDDEN_TANTIVY_QUERY_CONSTRUCTORS: frozenset[str] = frozenset(
    {
        "term_query",
        "phrase_query",
        "fuzzy_term_query",
        "const_score_query",
        "boost_query",
        "disjunction_max_query",
        "range_query",
    }
)
_SINGLE_CALLER_FUZZY_ENTRYPOINTS: frozenset[str] = frozenset(
    {
        "parse_fuzzy_query",
        "tokenize_stem_input",
    }
)
_SUBPROCESS_CALL_NAMES: frozenset[str] = frozenset(
    {"run", "Popen", "call", "check_output", "check_call"}
)
_MUTATING_METHODS: frozenset[str] = frozenset(
    {
        "append",
        "extend",
        "insert",
        "pop",
        "remove",
        "clear",
        "update",
        "setdefault",
        "add",
        "discard",
    }
)
_LEGACY_ALIAS_SUBSCRIPT_BASES: frozenset[str] = frozenset(
    {
        "dict",
        "tuple",
        "list",
        "set",
        "frozenset",
        "Mapping",
        "Sequence",
        "Callable",
        "Annotated",
    }
)
_TAGGED_UNION_MODULES: frozenset[str] = frozenset(
    {
        "config/models.py",
        "core/diff.py",
        "core/excel_localize.py",
        "query/models.py",
    }
)

WITHOUT_ROWID_TABLES: frozenset[str] = frozenset(
    {
        "text_records",
        "readable_titles",
        "text_excel_refs",
        "changelog_entries",
        "activities",
        "chapters",
        "dialogue_collections",
        "activity_links",
        "quests",
        "subquests",
        "quest_subtitles",
        "collection_speaker_counts",
        "dialogue_changelog_lines",
        "dialogue_changelog_collections",
        "dialogue_changelog_speakers",
        "dialogue_voice_refs",
        "redacted_collection_voice_cues",
        "redacted_lines",
    }
)


def _iter_py_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.rglob("*.py") if "__pycache__" not in p.parts)


def _extract_internal_top_packages(py_file: Path) -> set[tuple[str, int]]:
    rel = py_file.relative_to(SRC_ROOT)
    pkg_parts = list(rel.parts[:-1])
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: set[tuple[str, int]] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                if parts[0] == "homodgcat":
                    found.add((parts[1] if len(parts) > 1 else "", node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                up = node.level - 1
                base = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                mod_parts = node.module.split(".") if node.module else []
                resolved = base + mod_parts
                if resolved:
                    found.add((resolved[0], node.lineno))
                else:
                    for alias in node.names:
                        found.add((alias.name.split(".")[0], node.lineno))
            elif node.module:
                parts = node.module.split(".")
                if parts[0] == "homodgcat":
                    if len(parts) > 1:
                        found.add((parts[1], node.lineno))
                    else:
                        for alias in node.names:
                            found.add((alias.name.split(".")[0], node.lineno))
    return found


def test_package_import_dag_is_complete_and_acyclic() -> None:
    actual_packages = {p.name for p in SRC_ROOT.iterdir() if p.is_dir() and p.name != "__pycache__"}
    assert actual_packages == set(PACKAGE_ALLOWED_IMPORTS), (
        f"Top-level packages under src/homodgcat/ drifted from PACKAGE_ALLOWED_IMPORTS: "
        f"extra={actual_packages - set(PACKAGE_ALLOWED_IMPORTS)}, "
        f"missing={set(PACKAGE_ALLOWED_IMPORTS) - actual_packages}"
    )

    state: dict[str, int] = {}

    def _visit(pkg: str, path: list[str]) -> None:
        state[pkg] = 1
        for dep in sorted(PACKAGE_ALLOWED_IMPORTS[pkg] - {pkg}):
            if state.get(dep) == 1:
                raise AssertionError(
                    f"Cycle in PACKAGE_ALLOWED_IMPORTS: {' -> '.join([*path, dep])}"
                )
            if state.get(dep, 0) == 0:
                _visit(dep, [*path, dep])
        state[pkg] = 2

    for pkg in sorted(PACKAGE_ALLOWED_IMPORTS):
        if state.get(pkg, 0) == 0:
            _visit(pkg, [pkg])

    violations: list[str] = []
    for pkg, allowed in sorted(PACKAGE_ALLOWED_IMPORTS.items()):
        for py_file in _iter_py_files(SRC_ROOT / pkg):
            for imported_pkg, lineno in sorted(_extract_internal_top_packages(py_file)):
                if imported_pkg not in allowed:
                    rel = py_file.relative_to(REPO_ROOT)
                    violations.append(
                        f"{rel}:{lineno} imports homodgcat.{imported_pkg or '<root>'} "
                        f"(allowed: {sorted(allowed)})"
                    )
    assert not violations, "Package DAG layering violations:\n" + "\n".join(violations)


def test_checked_in_registry_integrity() -> None:
    registry = load_registry(CONFIG_ROOT / "registry.json")
    assert REL_CURRENT_SOURCE_ID in registry.entries

    rel_versions = sorted(
        ver
        for src in registry.entries.values()
        if src.channel == "REL"
        for ver in ((src.version,) if src.version is not None else tuple(src.commits))
    )
    beta_primary_versions = sorted(
        ver
        for sid, src in registry.entries.items()
        if src.channel == "BETA" and sid != BETA_READABLE_SOURCE_ID
        for ver in ((src.version,) if src.version is not None else tuple(src.commits))
    )
    assert len(rel_versions) >= 2
    latest_rel = rel_versions[-1]
    assert all(v.code > latest_rel.code for v in beta_primary_versions)

    assert not (CONFIG_ROOT / "schemas").exists(), (
        "Field mappings are build artifacts and must not be checked into config/schemas/"
    )


def test_checked_in_substitutions_integrity() -> None:
    subs = load_substitutions(CONFIG_ROOT / "substitutions.json")
    assert subs.placeholders.realnames, "Expected at least one realname substitution"
    for locale in LOCALES:
        assert subs.nickname(locale).strip()
        for rn_id in sorted(subs.placeholders.realnames):
            val = subs.realname(rn_id, locale)
            assert val is not None and val.strip()
        assert subs.talk_role("TALK_ROLE_PLAYER", locale)
        assert subs.talk_role("TALK_ROLE_MATE_AVATAR", locale)


def test_checked_in_manifest_pin_integrity() -> None:
    pin_path = CONFIG_ROOT / "manifest.sha256"
    raw = pin_path.read_text(encoding="utf-8")
    pin = load_manifest_pin(pin_path)
    assert raw == f"{pin}\n"


def test_tracked_markdown_allowlist() -> None:
    proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.md"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    found = {
        line.strip()
        for line in proc.stdout.splitlines()
        if line.strip() and (REPO_ROOT / line.strip()).is_file()
    }
    assert found == CHECKED_IN_MARKDOWN_ALLOWLIST, (
        f"Non-ignored markdown files drifted from allowlist: "
        f"unexpected={sorted(found - CHECKED_IN_MARKDOWN_ALLOWLIST)}, "
        f"missing={sorted(CHECKED_IN_MARKDOWN_ALLOWLIST - found)}"
    )


def test_readme_latest_versions_match_registry() -> None:
    registry = load_registry(CONFIG_ROOT / "registry.json")
    rel_versions = sorted(
        ver
        for src in registry.entries.values()
        if src.channel == "REL"
        for ver in ((src.version,) if src.version is not None else tuple(src.commits))
    )
    beta_primary_versions = sorted(
        ver
        for sid, src in registry.entries.items()
        if src.channel == "BETA" and sid != BETA_READABLE_SOURCE_ID
        for ver in ((src.version,) if src.version is not None else tuple(src.commits))
    )
    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    rel_match = _README_REL_VER_RE.search(readme_text)
    assert rel_match is not None, "README.md must state latest REL version as `REL `<version>``"
    assert rel_match.group(1) == rel_versions[-1].label

    if beta_primary_versions:
        beta_match = _README_BETA_VER_RE.search(readme_text)
        assert beta_match is not None, (
            "README.md must state latest BETA version as `BETA `<version>``"
        )
        assert beta_match.group(1) == beta_primary_versions[-1].label


def test_query_indexed_by_references_exist_in_schema_ddl() -> None:
    declared_indexes: set[str] = set()
    for ddl in INDEXES_DDL:
        match = _CREATE_INDEX_RE.search(ddl)
        assert match is not None, f"Could not parse index name from DDL: {ddl!r}"
        idx_name = match.group(1)
        assert idx_name not in declared_indexes, f"Duplicate index definition: {idx_name}"
        declared_indexes.add(idx_name)

    conn = sqlite3.connect(":memory:")
    try:
        for ddl in (*TABLES_DDL, *INDEXES_DDL):
            conn.execute(ddl)
        sqlite_indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            )
        }
    finally:
        conn.close()
    assert declared_indexes == sqlite_indexes

    referenced: list[tuple[Path, str]] = []
    for py_file in _iter_py_files(SRC_ROOT / "query"):
        source = py_file.read_text(encoding="utf-8")
        for match in _INDEXED_BY_RE.finditer(source):
            referenced.append((py_file.relative_to(REPO_ROOT), match.group(1)))

    assert referenced, "Expected at least one `INDEXED BY` query reference in src/homodgcat/query/"
    missing = [
        f"{rel}: INDEXED BY {idx_name}"
        for rel, idx_name in referenced
        if idx_name not in declared_indexes
    ]
    assert not missing, "Missing indexes referenced via INDEXED BY:\n" + "\n".join(missing)


def test_no_comments_or_docstrings() -> None:
    py_files = [*_iter_py_files(SRC_ROOT), *_iter_py_files(TESTS_ROOT)]
    assert py_files
    violations: list[str] = []
    for py_file in py_files:
        rel = py_file.relative_to(REPO_ROOT)
        file_violations: list[tuple[int, str]] = []
        with py_file.open("rb") as fh:
            for tok in tokenize.tokenize(fh.readline):
                if tok.type == tokenize.COMMENT:
                    file_violations.append(
                        (tok.start[0], f"{rel}:{tok.start[0]} comment: {tok.string}")
                    )
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
            ):
                file_violations.append(
                    (node.lineno, f"{rel}:{node.lineno} standalone string literal / docstring")
                )
        violations.extend(msg for _, msg in sorted(file_violations))
    assert not violations, "Comments and docstrings are forbidden:\n" + "\n".join(violations)


def test_internal_package_inits_are_empty() -> None:
    init_files = sorted(SRC_ROOT.rglob("__init__.py"))
    actual_rels = {p.relative_to(REPO_ROOT).as_posix() for p in init_files}
    missing_allowed = ALLOWED_NONEMPTY_INITS - actual_rels
    assert not missing_allowed, (
        f"Expected package __init__.py files missing: {sorted(missing_allowed)}"
    )

    unexpected_nonempty: list[str] = []
    unexpected_empty: list[str] = []
    for py_file in init_files:
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        has_content = bool(py_file.read_text(encoding="utf-8").strip())
        if rel in ALLOWED_NONEMPTY_INITS:
            if not has_content:
                unexpected_empty.append(rel)
        elif has_content:
            unexpected_nonempty.append(rel)

    assert not unexpected_empty, (
        f"Public package __init__.py unexpectedly empty: {unexpected_empty}"
    )
    assert not unexpected_nonempty, (
        f"Internal package __init__.py files must stay empty: {unexpected_nonempty}"
    )


def test_pyproject_lint_ignores_are_strict() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    lint = data.get("tool", {}).get("ruff", {}).get("lint", {})
    assert not lint.get("ignore"), f"Global ruff ignores are forbidden: {lint.get('ignore')!r}"
    assert not lint.get("extend-ignore"), (
        f"Global ruff extend-ignore is forbidden: {lint.get('extend-ignore')!r}"
    )
    assert not lint.get("extend-per-file-ignores"), (
        f"Global ruff extend-per-file-ignores is forbidden: {lint.get('extend-per-file-ignores')!r}"
    )
    assert lint.get("per-file-ignores") == {"tests/*.py": ["RUF001"]}
    ty = data.get("tool", {}).get("ty", {})
    ty_rules = ty.get("rules", {})
    weak_ty_rules = {rule: level for rule, level in ty_rules.items() if level != "error"}
    assert not weak_ty_rules, f"ty rules may only tighten severities to 'error': {weak_ty_rules!r}"
    assert not ty.get("overrides"), f"Per-file ty overrides are forbidden: {ty.get('overrides')!r}"


def _github_heading_slugs(md_path: Path) -> set[str]:
    text = _FENCED_CODE_RE.sub("", md_path.read_text(encoding="utf-8"))
    slugs: set[str] = set()
    counts: dict[str, int] = {}
    for line in text.splitlines():
        match = _MD_HEADING_RE.match(line)
        if match is None:
            continue
        raw_title = match.group(2).replace("`", "").replace("*", "").lower()
        base = re.sub(r"[^a-z0-9 _-]", "", raw_title).strip().replace(" ", "-")
        idx = counts.get(base, 0)
        counts[base] = idx + 1
        slugs.add(base if idx == 0 else f"{base}-{idx}")
    return slugs


def test_markdown_relative_links_resolve() -> None:
    slug_cache: dict[Path, set[str]] = {}
    broken: list[str] = []

    for doc_name in sorted(CHECKED_IN_MARKDOWN_ALLOWLIST):
        doc_path = REPO_ROOT / doc_name
        raw = doc_path.read_text(encoding="utf-8")
        stripped = _INLINE_CODE_RE.sub("", _FENCED_CODE_RE.sub("", raw))
        for match in _MD_LINK_RE.finditer(stripped):
            target = match.group(1)
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            path_part, _, fragment = target.partition("#")
            resolved = (doc_path.parent / path_part).resolve() if path_part else doc_path.resolve()
            if not resolved.is_relative_to(REPO_ROOT) or not resolved.exists():
                broken.append(f"{doc_name}: broken link target {target!r}")
                continue
            if fragment and resolved.suffix == ".md":
                slugs = slug_cache.setdefault(resolved, _github_heading_slugs(resolved))
                if fragment not in slugs:
                    broken.append(
                        f"{doc_name}: missing heading anchor #{fragment} in {path_part or doc_name}"
                    )

    assert not broken, "Broken markdown relative links:\n" + "\n".join(broken)


def _is_private_name(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _has_private_dotted_segment(target: str) -> bool:
    return "." in target and any(_is_private_name(part) for part in target.split("."))


def _const_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _private_dynamic_access_reason(node: ast.Call) -> str | None:
    func_name: str | None = None
    is_attr_call = False
    if isinstance(node.func, ast.Name):
        func_name = node.func.id
    elif isinstance(node.func, ast.Attribute):
        func_name = node.func.attr
        is_attr_call = True

    if func_name is None:
        return None

    kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}

    if func_name in {"getattr", "hasattr", "setattr", "delattr"} or (
        is_attr_call and func_name == "object"
    ):
        attr_node = (
            node.args[1] if len(node.args) >= 2 else kw_map.get("name") or kw_map.get("attribute")
        )
        attr_val = _const_str(attr_node)
        if attr_val is not None and _is_private_name(attr_val):
            return f"accesses or patches private attribute {attr_val!r} via {func_name}"

    if func_name in {"setattr", "delattr", "patch"}:
        target_node = node.args[0] if node.args else kw_map.get("target")
        target_val = _const_str(target_node)
        if target_val is not None and _has_private_dotted_segment(target_val):
            return f"patches private target {target_val!r} via {func_name}"

    return None


def test_tests_avoid_private_access() -> None:
    violations: list[str] = []
    for py_file in _iter_py_files(TESTS_ROOT):
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith("homodgcat")
            ):
                if any(_is_private_name(part) for part in node.module.split(".")):
                    violations.append(f"{rel}:{node.lineno} imports private module {node.module}")
                for alias in node.names:
                    if _is_private_name(alias.name):
                        violations.append(
                            f"{rel}:{node.lineno} imports private symbol {node.module}.{alias.name}"
                        )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("homodgcat") and any(
                        _is_private_name(part) for part in alias.name.split(".")
                    ):
                        violations.append(
                            f"{rel}:{node.lineno} imports private module {alias.name}"
                        )
            elif isinstance(node, ast.Attribute) and _is_private_name(node.attr):
                if not (isinstance(node.value, ast.Name) and node.value.id in {"self", "cls"}):
                    violations.append(
                        f"{rel}:{node.lineno} accesses private attribute .{node.attr}"
                    )
            elif isinstance(node, ast.Call):
                reason = _private_dynamic_access_reason(node)
                if reason is not None:
                    violations.append(f"{rel}:{node.lineno} {reason}")

    assert not violations, "Tests must not access private internals:\n" + "\n".join(
        sorted(violations)
    )


def _find_disallowed_sequence_origins(tp: object) -> list[str]:
    if tp in (tuple, set, frozenset) and isinstance(tp, type):
        return [tp.__name__]
    origin = typing.get_origin(tp)
    if origin in (tuple, set, frozenset):
        return [origin.__name__]
    found: list[str] = []
    for arg in typing.get_args(tp):
        found.extend(_find_disallowed_sequence_origins(arg))
    return found


def _collect_reachable_structs(tp: object, out: set[type[msgspec.Struct]]) -> None:
    if isinstance(tp, type) and issubclass(tp, msgspec.Struct):
        if tp in out:
            return
        out.add(tp)
        for field_info in msgspec.structs.fields(tp):
            _collect_reachable_structs(field_info.type, out)
        return
    for arg in typing.get_args(tp):
        _collect_reachable_structs(arg, out)


def _discover_strict_input_structs() -> set[type[msgspec.Struct]]:
    discovered: set[type[msgspec.Struct]] = set()
    _collect_reachable_structs(TextFilterBase, discovered)
    for sub in TextFilterBase.__subclasses__():
        _collect_reachable_structs(sub, discovered)

    entrypoints: list[object] = [BundleSearcher.__init__]
    for service_cls in (TextService, DialogueService, ExcelService):
        for name, member in inspect.getmembers(service_cls, predicate=callable):
            if not name.startswith("_"):
                entrypoints.append(member)

    for fn in entrypoints:
        hints = typing.get_type_hints(fn)
        for param_name, hint in hints.items():
            if param_name != "return":
                _collect_reachable_structs(hint, discovered)
    return discovered


def test_public_query_models_wire_contract() -> None:
    query_all = set(public_query.__all__)
    models_all = set(query_models.__all__)
    assert models_all <= query_all, (
        f"Public query.models symbols missing from homodgcat.query.__all__: "
        f"{sorted(models_all - query_all)}"
    )

    defined_structs = {
        name
        for name, obj in vars(query_models).items()
        if not name.startswith("_")
        and isinstance(obj, type)
        and issubclass(obj, msgspec.Struct)
        and obj.__module__ == query_models.__name__
    }
    assert defined_structs <= models_all, (
        f"Public Structs in query.models missing from __all__: "
        f"{sorted(defined_structs - models_all)}"
    )

    defined_unions = {
        name
        for name, obj in vars(query_models).items()
        if not name.startswith("_")
        and (isinstance(obj, types.UnionType) or typing.get_origin(obj) is typing.Union)
    }
    assert defined_unions <= models_all, (
        f"Public unions in query.models missing from __all__: {sorted(defined_unions - models_all)}"
    )

    exported_structs: dict[str, type[msgspec.Struct]] = {}
    exported_unions: dict[str, object] = {}
    for name in sorted(query_all):
        obj = getattr(public_query, name)
        if isinstance(obj, type) and issubclass(obj, msgspec.Struct):
            exported_structs[name] = obj
        elif isinstance(obj, types.UnionType) or typing.get_origin(obj) is typing.Union:
            exported_unions[name] = obj

    assert exported_structs
    assert exported_unions
    strict_input_structs = _discover_strict_input_structs()
    assert strict_input_structs
    assert strict_input_structs <= set(exported_structs.values())

    violations: list[str] = []
    for name, cls in sorted(exported_structs.items()):
        cfg = cls.__struct_config__
        if not cfg.frozen:
            violations.append(f"{name}: must set frozen=True")
        non_kw = [
            p.name
            for p in inspect.signature(cls).parameters.values()
            if p.kind != inspect.Parameter.KEYWORD_ONLY
        ]
        if non_kw:
            violations.append(f"{name}: non-keyword-only fields {non_kw}")
        if cls in strict_input_structs and not cfg.forbid_unknown_fields:
            violations.append(f"{name}: input struct must set forbid_unknown_fields=True")
        for field_info in msgspec.structs.fields(cls):
            if not _SNAKE_CASE_RE.match(field_info.name) or not _SNAKE_CASE_RE.match(
                field_info.encode_name
            ):
                violations.append(
                    f"{name}.{field_info.name}: non-snake_case field or encode_name "
                    f"({field_info.encode_name!r})"
                )
            bad_seqs = _find_disallowed_sequence_origins(field_info.type)
            if bad_seqs:
                violations.append(
                    f"{name}.{field_info.name}: disallowed sequence type(s) {bad_seqs}"
                )

    for union_name, union_obj in sorted(exported_unions.items()):
        members = typing.get_args(union_obj)
        assert members, f"{union_name}: union has no members"
        tag_fields: set[str] = set()
        tags: set[str] = set()
        for member in members:
            if not (isinstance(member, type) and issubclass(member, msgspec.Struct)):
                violations.append(f"{union_name}: non-Struct union member {member!r}")
                continue
            cfg = member.__struct_config__
            if not isinstance(cfg.tag_field, str) or not cfg.tag_field:
                violations.append(f"{union_name}.{member.__name__}: missing explicit tag_field")
            else:
                tag_fields.add(cfg.tag_field)
            if not isinstance(cfg.tag, str) or not cfg.tag:
                violations.append(f"{union_name}.{member.__name__}: missing explicit tag")
            elif cfg.tag in tags:
                violations.append(f"{union_name}: duplicate tag {cfg.tag!r}")
            else:
                tags.add(cfg.tag)
        if len(tag_fields) != 1:
            violations.append(f"{union_name}: inconsistent tag_field values {sorted(tag_fields)}")

    assert not violations, "Public query wire-contract violations:\n" + "\n".join(violations)


def test_sqlite_storage_layout_invariants() -> None:
    conn = sqlite3.connect(":memory:")
    try:
        for ddl in TABLES_DDL:
            conn.execute(ddl)
        tables: dict[str, str] = dict(
            conn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        )
        assert set(tables) >= WITHOUT_ROWID_TABLES

        for table_name in sorted(WITHOUT_ROWID_TABLES):
            assert _WITHOUT_ROWID_RE.search(tables[table_name]) is not None, (
                f"{table_name} must use WITHOUT ROWID"
            )

        blob_tables: list[str] = []
        for table_name, ddl_sql in sorted(tables.items()):
            col_types = [
                str(row[2]).upper() for row in conn.execute(f'PRAGMA table_info("{table_name}")')
            ]
            blob_positions = [i for i, col_type in enumerate(col_types) if "BLOB" in col_type]
            if not blob_positions:
                continue
            blob_tables.append(table_name)
            assert _WITHOUT_ROWID_RE.search(ddl_sql) is None, (
                f"BLOB-bearing table {table_name} must omit WITHOUT ROWID"
            )
            non_blob_positions = [
                i for i, col_type in enumerate(col_types) if "BLOB" not in col_type
            ]
            if non_blob_positions:
                assert min(blob_positions) > max(non_blob_positions), (
                    f"BLOB columns in {table_name} must be strictly trailing: {col_types}"
                )
        assert blob_tables
    finally:
        conn.close()


def _is_spawn_get_context_call(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    is_get_context = (isinstance(node.func, ast.Name) and node.func.id == "get_context") or (
        isinstance(node.func, ast.Attribute) and node.func.attr == "get_context"
    )
    if not is_get_context:
        return False
    method_node = node.args[0] if node.args else None
    if method_node is None:
        for kw in node.keywords:
            if kw.arg == "method":
                method_node = kw.value
                break
    return _const_str(method_node) == "spawn"


def test_multiprocessing_uses_spawn_context() -> None:
    executor_calls = 0
    violations: list[str] = []
    for py_file in _iter_py_files(SRC_ROOT):
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        mp_aliases: set[str] = {"multiprocessing"}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in {"multiprocessing", "multiprocessing.pool"}:
                        mp_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module in {
                "multiprocessing",
                "multiprocessing.pool",
            }:
                for alias in node.names:
                    if alias.name == "Pool":
                        violations.append(f"{rel}:{node.lineno} imports {node.module}.Pool")
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            func_name = (
                func.id
                if isinstance(func, ast.Name)
                else func.attr
                if isinstance(func, ast.Attribute)
                else None
            )
            if func_name == "ProcessPoolExecutor":
                executor_calls += 1
                mp_ctx = next((kw.value for kw in node.keywords if kw.arg == "mp_context"), None)
                if mp_ctx is None or not _is_spawn_get_context_call(mp_ctx):
                    violations.append(
                        f"{rel}:{node.lineno} ProcessPoolExecutor must pass "
                        "mp_context=multiprocessing.get_context('spawn')"
                    )
                init_node = next(
                    (kw.value for kw in node.keywords if kw.arg == "initializer"), None
                )
                init_name = (
                    init_node.id
                    if isinstance(init_node, ast.Name)
                    else init_node.attr
                    if isinstance(init_node, ast.Attribute)
                    else None
                )
                if init_name != "configure_worker_logging":
                    violations.append(
                        f"{rel}:{node.lineno} ProcessPoolExecutor must pass "
                        "initializer=configure_worker_logging"
                    )
            elif (
                isinstance(func, ast.Attribute)
                and func.attr == "Pool"
                and isinstance(func.value, ast.Name)
                and func.value.id in mp_aliases
            ):
                violations.append(f"{rel}:{node.lineno} calls {func.value.id}.Pool")
            elif func_name in {"get_context", "set_start_method"}:
                arg_node = node.args[0] if node.args else None
                if arg_node is None:
                    arg_node = next((kw.value for kw in node.keywords if kw.arg == "method"), None)
                method_val = _const_str(arg_node)
                if method_val != "spawn":
                    violations.append(
                        f"{rel}:{node.lineno} {func_name} must pass literal 'spawn', "
                        f"got {method_val!r}"
                    )

    assert executor_calls > 0
    assert not violations, "Multiprocessing spawn-context violations:\n" + "\n".join(violations)


def test_no_tracked_sources_json_or_local_paths() -> None:
    tracked_sources = subprocess.run(
        ["git", "ls-files", "sources.json"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert tracked_sources.stdout.strip() == "", "sources.json must stay untracked"

    proc = subprocess.run(
        [
            "git",
            "ls-files",
            "config",
            "sources.example.json",
            "src",
            "tests",
            "web",
            *sorted(CHECKED_IN_MARKDOWN_ALLOWLIST),
        ],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    violations: list[str] = []
    for line in proc.stdout.splitlines():
        rel_str = line.strip()
        if not rel_str:
            continue
        path = REPO_ROOT / rel_str
        if not path.is_file() or path.suffix.lower() in _BINARY_ASSET_SUFFIXES:
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, row in enumerate(text.splitlines(), start=1):
            match = _HARDCODED_PATH_RE.search(row)
            if match is not None:
                violations.append(f"{rel_str}:{lineno} contains hardcoded path {match.group(0)!r}")

    assert not violations, "Hardcoded local paths found in tracked files:\n" + "\n".join(violations)


def test_readme_sources_match_registry() -> None:
    registry = load_registry(CONFIG_ROOT / "registry.json")
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    section_match = re.search(
        r"^## Data Sources and Configuration\s*$(.*?)(?=^## |\Z)",
        readme,
        re.MULTILINE | re.DOTALL,
    )
    assert section_match is not None, (
        "README.md must contain a `## Data Sources and Configuration` section"
    )
    documented = {m.group(1).strip() for m in _README_SOURCE_ID_RE.finditer(section_match.group(1))}
    expected = set(registry.entries)
    assert documented == expected, (
        f"README.md data sources drifted from config/registry.json: "
        f"missing={sorted(expected - documented)}, unexpected={sorted(documented - expected)}"
    )


def test_dialogue_service_exposes_channel_parameter() -> None:
    public_methods = [
        (name, obj)
        for name, obj in inspect.getmembers(DialogueService, predicate=callable)
        if not name.startswith("_")
    ]
    assert public_methods
    violations: list[str] = []
    for name, method in sorted(public_methods):
        param = inspect.signature(method).parameters.get("channel")
        if param is None:
            violations.append(f"{name}: missing 'channel' parameter")
        elif param.default != "REL":
            violations.append(f"{name}: 'channel' default is {param.default!r}, expected 'REL'")
    assert not violations, (
        "DialogueService public methods must expose channel='REL':\n" + "\n".join(violations)
    )


def test_tantivy_schema_queries_stay_in_tantivy_query() -> None:
    query_dir = SRC_ROOT / "query"
    violations: list[str] = []
    for py_file in _iter_py_files(query_dir):
        if py_file.name == "tantivy_query.py":
            continue
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _FORBIDDEN_TANTIVY_QUERY_CONSTRUCTORS
                and (
                    (isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "Query")
                    or (isinstance(node.func.value, ast.Name) and node.func.value.id == "Query")
                )
            ):
                violations.append(f"{rel}:{node.lineno} calls Query.{node.func.attr}")

    assert not violations, (
        "Schema-field Tantivy queries must live in homodgcat.query.tantivy_query:\n"
        + "\n".join(sorted(violations))
    )


def test_tantivy_query_single_fuzzy_pipeline() -> None:
    tq_path = SRC_ROOT / "query" / "tantivy_query.py"
    tree = ast.parse(tq_path.read_text(encoding="utf-8"), filename=str(tq_path))
    callers: dict[str, set[str]] = {name: set() for name in _SINGLE_CALLER_FUZZY_ENTRYPOINTS}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for child in ast.walk(node):
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id in callers
            ):
                callers[child.func.id].add(node.name)

    violations = [
        f"{helper} called by {sorted(funcs)}"
        for helper, funcs in sorted(callers.items())
        if len(funcs) != 1
    ]
    assert not violations, (
        "tantivy_query.py must keep a single parameterized fuzzy pipeline:\n"
        + "\n".join(violations)
    )


def _internal_query_submodules() -> set[str]:
    return {
        f"homodgcat.query.{py_file.stem}"
        for py_file in _iter_py_files(SRC_ROOT / "query")
        if py_file.name not in {"__init__.py", "models.py"}
    }


def test_tests_use_public_query_seam() -> None:
    internal_submodules = _internal_query_submodules()
    assert internal_submodules
    violations: list[str] = []
    for py_file in _iter_py_files(TESTS_ROOT):
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in internal_submodules:
                    violations.append(f"{rel}:{node.lineno} imports internal {node.module}")
                elif node.module == "homodgcat.query":
                    for alias in node.names:
                        if f"homodgcat.query.{alias.name}" in internal_submodules:
                            violations.append(
                                f"{rel}:{node.lineno} imports internal homodgcat.query.{alias.name}"
                            )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in internal_submodules:
                        violations.append(f"{rel}:{node.lineno} imports internal {alias.name}")

    assert not violations, (
        "Tests must use public homodgcat.query exports instead of internal query submodules:\n"
        + "\n".join(sorted(violations))
    )


def test_tests_avoid_sqlite_query_plan_coupling() -> None:
    violations: list[str] = []
    for py_file in _iter_py_files(TESTS_ROOT):
        if py_file.name == "test_architecture.py":
            continue
        rel = py_file.relative_to(REPO_ROOT)
        for lineno, line in enumerate(py_file.read_text(encoding="utf-8").splitlines(), start=1):
            if "EXPLAIN QUERY PLAN" in line.upper():
                violations.append(f"{rel}:{lineno} couples test to SQLite EXPLAIN QUERY PLAN")

    assert not violations, (
        "Tests must not couple to SQLite EXPLAIN QUERY PLAN output:\n" + "\n".join(violations)
    )


def test_subprocess_text_calls_specify_encoding() -> None:
    checked_calls = 0
    violations: list[str] = []
    for py_file in [*_iter_py_files(SRC_ROOT), *_iter_py_files(TESTS_ROOT)]:
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        sub_aliases: set[str] = set()
        direct_calls: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "subprocess":
                        sub_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
                for alias in node.names:
                    if alias.name in _SUBPROCESS_CALL_NAMES:
                        direct_calls.add(alias.asname or alias.name)
        if not sub_aliases and not direct_calls:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            is_sub_call = (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in _SUBPROCESS_CALL_NAMES
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in sub_aliases
            ) or (isinstance(node.func, ast.Name) and node.func.id in direct_calls)
            if not is_sub_call:
                continue
            kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
            if not any(
                (v := kw_map.get(k)) is not None
                and not (isinstance(v, ast.Constant) and v.value in (False, None))
                for k in ("text", "universal_newlines", "errors")
            ):
                continue
            checked_calls += 1
            enc_kw = kw_map.get("encoding")
            if enc_kw is None or (isinstance(enc_kw, ast.Constant) and enc_kw.value is None):
                violations.append(
                    f"{rel}:{node.lineno} text-mode subprocess call must specify encoding="
                )

    assert checked_calls > 0
    assert not violations, "Subprocess text-mode encoding violations:\n" + "\n".join(violations)


def _import_all_homodgcat_modules() -> None:
    for mod_info in pkgutil.walk_packages(homodgcat.__path__, f"{homodgcat.__name__}."):
        importlib.import_module(mod_info.name)


def _all_homodgcat_structs() -> list[type[msgspec.Struct]]:
    _import_all_homodgcat_modules()
    seen: set[type[msgspec.Struct]] = set()
    stack: list[type[msgspec.Struct]] = list(msgspec.Struct.__subclasses__())
    out: list[type[msgspec.Struct]] = []
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        stack.extend(cls.__subclasses__())
        if cls.__module__.startswith("homodgcat."):
            out.append(cls)
    return sorted(out, key=lambda cls: (cls.__module__, cls.__qualname__))


def test_all_src_struct_fields_are_snake_case() -> None:
    structs = _all_homodgcat_structs()
    assert structs
    violations: list[str] = []
    for cls in structs:
        pattern = _PRIVATE_SNAKE_CASE_RE if cls.__name__.startswith("_") else _SNAKE_CASE_RE
        for field_info in msgspec.structs.fields(cls):
            if not pattern.match(field_info.name):
                violations.append(f"{cls.__module__}.{cls.__qualname__}.{field_info.name}")

    assert not violations, "Non-snake_case msgspec.Struct fields in src:\n" + "\n".join(violations)


def test_public_functions_avoid_private_parameters() -> None:
    violations: list[str] = []
    for py_file in _iter_py_files(SRC_ROOT):
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        funcs: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not _is_private_name(
                node.name
            ):
                funcs.append(node)
            elif isinstance(node, ast.ClassDef) and not _is_private_name(node.name):
                for item in node.body:
                    if isinstance(
                        item, (ast.FunctionDef, ast.AsyncFunctionDef)
                    ) and not _is_private_name(item.name):
                        funcs.append(item)
        for fn in funcs:
            params = [arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)]
            if fn.args.vararg is not None:
                params.append(fn.args.vararg.arg)
            if fn.args.kwarg is not None:
                params.append(fn.args.kwarg.arg)
            bad = [name for name in params if name.startswith("_") and name != "_"]
            if bad:
                violations.append(f"{rel}:{fn.lineno} {fn.name} has private param(s) {bad}")

    assert not violations, "Public functions must not define _-prefixed parameters:\n" + "\n".join(
        sorted(violations)
    )


def _trailing_attr_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def test_exception_classes_end_with_error() -> None:
    violations: list[str] = []
    for py_file in _iter_py_files(SRC_ROOT):
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            base_names = [
                name for base in node.bases if (name := _trailing_attr_name(base)) is not None
            ]
            if any(name.endswith(("Exception", "Error")) for name in base_names) and not (
                node.name.endswith("Error")
            ):
                violations.append(
                    f"{rel}:{node.lineno} {node.name}({', '.join(base_names)}) "
                    "must end with 'Error'"
                )

    assert not violations, "Exception classes must end with 'Error':\n" + "\n".join(
        sorted(violations)
    )


def _is_bool_return_annotation(node: ast.expr | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        stripped = node.value.strip()
        return stripped == "bool" or stripped.startswith(("TypeGuard[", "TypeIs["))
    if _trailing_attr_name(node) == "bool":
        return True
    if isinstance(node, ast.Subscript):
        return _trailing_attr_name(node.value) in {"TypeGuard", "TypeIs"}
    return False


def test_is_prefixed_functions_return_bool() -> None:
    violations: list[str] = []
    for py_file in _iter_py_files(SRC_ROOT):
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith(("is_", "_is_"))
                and not _is_bool_return_annotation(node.returns)
            ):
                ret_desc = ast.unparse(node.returns) if node.returns is not None else "<missing>"
                violations.append(
                    f"{rel}:{node.lineno} {node.name} has non-bool return {ret_desc!r}"
                )

    assert not violations, "is_*/_is_* functions must have bool return annotation:\n" + "\n".join(
        sorted(violations)
    )


def test_upper_snake_globals_are_not_mutated() -> None:
    violations: list[str] = []
    for py_file in _iter_py_files(SRC_ROOT):
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        upper_globals: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and _UPPER_SNAKE_RE.match(target.id):
                        upper_globals.add(target.id)
            elif (
                isinstance(node, (ast.AnnAssign, ast.AugAssign))
                and isinstance(node.target, ast.Name)
                and _UPPER_SNAKE_RE.match(node.target.id)
            ):
                upper_globals.add(node.target.id)
        if not upper_globals:
            continue
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Subscript)
                    and isinstance(child.ctx, (ast.Store, ast.Del))
                    and isinstance(child.value, ast.Name)
                    and child.value.id in upper_globals
                ):
                    violations.append(
                        f"{rel}:{child.lineno} mutates global {child.value.id} via subscript"
                    )
                elif (
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Attribute)
                    and child.func.attr in _MUTATING_METHODS
                    and isinstance(child.func.value, ast.Name)
                    and child.func.value.id in upper_globals
                ):
                    violations.append(
                        f"{rel}:{child.lineno} mutates global {child.func.value.id} via "
                        f".{child.func.attr}()"
                    )

    assert not violations, "UPPER_SNAKE_CASE module globals must not be mutated:\n" + "\n".join(
        sorted(violations)
    )


def _is_exempt_runtime_tagged_union(py_file: Path, target_name: str) -> bool:
    if not py_file.is_relative_to(SRC_ROOT):
        return False
    rel_src = py_file.relative_to(SRC_ROOT).as_posix()
    if rel_src not in _TAGGED_UNION_MODULES:
        return False
    mod_name = "homodgcat." + py_file.relative_to(SRC_ROOT).with_suffix("").as_posix().replace(
        "/", "."
    )
    mod = importlib.import_module(mod_name)
    obj = getattr(mod, target_name, None)
    if not isinstance(obj, types.UnionType):
        return False
    members = typing.get_args(obj)
    return bool(members) and all(
        isinstance(member, type)
        and issubclass(member, msgspec.Struct)
        and isinstance(member.__struct_config__.tag, str)
        and bool(member.__struct_config__.tag)
        for member in members
    )


def test_internal_type_aliases_use_pep695() -> None:
    violations: list[str] = []
    for py_file in [*_iter_py_files(SRC_ROOT), *_iter_py_files(TESTS_ROOT)]:
        rel = py_file.relative_to(REPO_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in tree.body:
            if (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and _trailing_attr_name(node.annotation) == "TypeAlias"
            ):
                violations.append(
                    f"{rel}:{node.lineno} {node.target.id} uses legacy TypeAlias annotation"
                )
            elif (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                target_name = node.targets[0].id
                if isinstance(node.value, ast.Subscript):
                    base_name = _trailing_attr_name(node.value.value)
                    if base_name in _LEGACY_ALIAS_SUBSCRIPT_BASES:
                        violations.append(
                            f"{rel}:{node.lineno} {target_name} = {base_name}[...] must use "
                            "'type ... = ...'"
                        )
                elif (
                    isinstance(node.value, ast.BinOp)
                    and isinstance(node.value.op, ast.BitOr)
                    and not _is_exempt_runtime_tagged_union(py_file, target_name)
                ):
                    violations.append(
                        f"{rel}:{node.lineno} {target_name} = ... | ... must use 'type ... = ...'"
                    )

    assert not violations, "Legacy module-level type aliases must use PEP 695:\n" + "\n".join(
        sorted(violations)
    )

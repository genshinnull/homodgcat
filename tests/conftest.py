from __future__ import annotations

from pathlib import Path

import pytest

from homodgcat.bundle.models import Manifest

from ._fixtures import (
    SyntheticWorkspace,
    build_synthetic_workspace,
    load_synthetic_workspace,
    shared_compiled_bundle,
    shared_fixture_dir,
)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def synthetic_workspace(tmp_path_factory: pytest.TempPathFactory) -> SyntheticWorkspace:
    root = shared_fixture_dir(tmp_path_factory, "homodgcat_ws", build_synthetic_workspace)
    return load_synthetic_workspace(root)


@pytest.fixture(scope="session")
def schema_cli_workspace(tmp_path_factory: pytest.TempPathFactory) -> SyntheticWorkspace:
    root = shared_fixture_dir(
        tmp_path_factory,
        "homodgcat_schema_cli_ws",
        lambda d: build_synthetic_workspace(d, pad_for_schema_cli=True),
    )
    return load_synthetic_workspace(root)


@pytest.fixture(scope="session")
def compiled_bundle_rel_beta(
    synthetic_workspace: SyntheticWorkspace, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Manifest]:
    return shared_compiled_bundle(
        tmp_path_factory, "bundle_rel_beta", synthetic_workspace, rel_only=False
    )


@pytest.fixture(scope="session")
def compiled_bundle_rel_only(
    synthetic_workspace: SyntheticWorkspace, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Manifest]:
    return shared_compiled_bundle(
        tmp_path_factory, "bundle_rel_only", synthetic_workspace, rel_only=True
    )

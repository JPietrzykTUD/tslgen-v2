"""Shared fixtures: locate the corpus and build a catalog once."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from tslc.catalog.builder import CatalogBuilder
from tslc.catalog.machine_profiles import MachineProfile, load_machine_profiles_checked
from tslc.catalog.model import Catalog
from tslc.backend.helper_requirements import (
    BackendHelperPlan,
    CPP_HELPER_MANIFEST,
    RUST_HELPER_MANIFEST,
)
from tslc.compiler_assets import (
    RenderAssets,
    load_default_render_assets,
    load_default_tsl_grammar,
)
from tslc.sources import SourceLoader
from tslc.syntax.parser import TslParser

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DATA_ROOT = _REPO_ROOT / "tsldata"
_MACHINE_PROFILES = _REPO_ROOT / "supplementary" / "buildsystem" / "machine_profiles.json"
_GENERATED_BUILD_MARK = "generated_build"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-generated-builds",
        action="store_true",
        default=False,
        help="run tests that compile or execute generated C++/Rust projects",
    )
    parser.addoption(
        "--forbid-skips",
        action="store_true",
        default=False,
        help="fail a test that skips itself, for example because a tool is missing",
    )
    parser.addoption(
        "--shard",
        type=_shard,
        default=(0, 1),
        metavar="INDEX/COUNT",
        help="run only every COUNT-th test, starting with test INDEX",
    )


def _shard(value: str) -> tuple[int, int]:
    index, count = (int(part) for part in value.split("/"))
    if not 0 <= index < count:
        raise ValueError(value)
    return index, count


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        f"{_GENERATED_BUILD_MARK}: compiles or executes generated C++/Rust projects",
    )


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],
) -> None:
    index, count = config.getoption("--shard")
    items[:] = items[index::count]
    if config.getoption("--run-generated-builds"):
        return
    skip_generated_build = pytest.mark.skip(
        reason="generated build/value tests require --run-generated-builds"
    )
    for item in items:
        if _GENERATED_BUILD_MARK in item.keywords:
            item.add_marker(skip_generated_build)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Iterator[None]:
    outcome = yield
    report = outcome.get_result()
    if report.skipped and item.config.getoption("--forbid-skips"):
        report.outcome = "failed"
        report.longrepr = f"skipped although skips are forbidden: {report.longrepr}"


@pytest.fixture(scope="session")
def tsl_grammar() -> str:
    return load_default_tsl_grammar()


@pytest.fixture(scope="session")
def render_assets() -> RenderAssets:
    return load_default_render_assets()


@pytest.fixture(scope="session")
def data_root() -> Path:
    return _DATA_ROOT


@pytest.fixture(scope="session")
def machine_profiles_path() -> Path:
    return _MACHINE_PROFILES


@pytest.fixture(scope="session")
def machine_profiles(catalog: Catalog) -> Mapping[str, MachineProfile]:
    result = load_machine_profiles_checked(_MACHINE_PROFILES, catalog.target_families)
    assert result.diagnostics == ()
    return result.profiles


@pytest.fixture(scope="session")
def fundamental_path() -> Path:
    return _DATA_ROOT / "primitives" / "arithmetic" / "fundamental.tsl"


@pytest.fixture(scope="session")
def catalog(tsl_grammar: str) -> Catalog:
    documents = SourceLoader().load_dir(_DATA_ROOT)
    assert documents.diagnostics == ()
    parsed = TslParser(tsl_grammar).parse(documents.documents)
    assert parsed.diagnostics == ()
    result = CatalogBuilder().build(parsed)
    assert result.catalog is not None
    return result.catalog


@pytest.fixture(scope="session")
def cpp_helper_plan(catalog: Catalog) -> BackendHelperPlan:
    return BackendHelperPlan.resolve(CPP_HELPER_MANIFEST, catalog)


@pytest.fixture(scope="session")
def rust_helper_plan(catalog: Catalog) -> BackendHelperPlan:
    return BackendHelperPlan.resolve(RUST_HELPER_MANIFEST, catalog)

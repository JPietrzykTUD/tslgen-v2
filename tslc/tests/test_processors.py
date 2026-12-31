"""Processors that a build can name, and the versions tailored for them."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from tslc.api import generate_project
from tslc.backend.cpp_processor import cpp_processor_detection
from tslc.backend.emitted_profile import EmittedProfile
from tslc.backend.processor_choice import validate_tailored_shapes
from tslc.benchmark.render_cpp import _render_policy_branch
from tslc.catalog.builder import CatalogBuilder
from tslc.catalog.model import Catalog
from tslc.catalog.processors import BackendProcessorMarkers, Processor
from tslc.catalog.validation import validate_catalog
from tslc.compiler_assets import load_default_tsl_grammar
from tslc.diagnostics import Diagnostic, has_errors
from tslc.sources import SourceDocument
from tslc.syntax.parser import TslParser

_SOURCE = """\
types:
  ints {types [si32]}
language cpp:
  si32 {type "int32_t"}
translation cpp:
  complete "return {value};"
extension one:
  extension_name "one"
  family "x86"
  vector_bits 128
  cpp:
    supported true
processors:
  acme:
    fast:
      profiles [quick]
      cpp:
        defined_by ["__acme_fast__"]
    slow:
      cpp:
        defined_by ["__acme_slow__"]
prim<v:=v> id(data):
  brief "Return the input."
  impls:
    one:
      ints:
        implementation:
          tsil "complete(data);"
        variants:
          first:
            tailored_for [acme::fast]
            reason "measured"
            tsil "complete(data);"
          second:
            tailored_for [acme::slow]
            reason "measured"
            tsil "complete(data);"
"""


def _catalog(source: str) -> tuple[Catalog, tuple[Diagnostic, ...]]:
    document = SourceDocument(Path("processors.tsl"), source, "d", "tsl")
    parsed = TslParser(load_default_tsl_grammar()).parse((document,))
    assert parsed.diagnostics == ()
    result = CatalogBuilder().build(parsed)
    assert result.catalog is not None
    return result.catalog, tuple(
        diagnostic
        for diagnostic in validate_catalog(
            result.catalog, parsed, required_backends=("cpp",)
        )
        if "PROCESSOR" in diagnostic.code or "VARIANT" in diagnostic.code
        or "processor" in diagnostic.message
    )


def test_processors_and_tailored_variants_are_promoted() -> None:
    catalog, diagnostics = _catalog(_SOURCE)

    assert diagnostics == ()
    assert tuple(catalog.processors) == ("acme::fast", "acme::slow")
    fast = catalog.processors["acme::fast"]
    assert fast.profiles == ("quick",)
    assert fast.markers("cpp").defined_by == ("__acme_fast__",)
    assert fast.markers("rust") == BackendProcessorMarkers()
    variants = catalog.primitive("id").implementations[0].variants
    assert [(item.tailored_for, item.reason) for item in variants] == [
        (("acme::fast",), "measured"),
        (("acme::slow",), "measured"),
    ]


@pytest.mark.parametrize(
    ("old", "new", "message"),
    (
        ("[acme::fast]", "[acme::fats]", "unknown processor 'acme::fats'"),
        ("[acme::slow]", "[acme::fast]", "are both tailored for 'acme::fast'"),
        ("[acme::fast]", "[]", "needs a non-empty list"),
        ('            reason "measured"\n', "", "needs a `reason`"),
        (
            "            tailored_for [acme::fast]\n",
            "",
            "needs a non-empty list",
        ),
        ('"__acme_slow__"', '"__acme_fast__"', "stands for both processor"),
        ("    slow:\n", "    Slow:\n", "lowercase letters"),
        ("        defined_by", "        define_by", "unknown field 'define_by'"),
    ),
)
def test_mistakes_with_processors_are_diagnosed(
    old: str, new: str, message: str
) -> None:
    _catalog_, diagnostics = _catalog(_SOURCE.replace(old, new, 1))

    assert any(message in diagnostic.message for diagnostic in diagnostics)
    assert all(diagnostic.location is not None for diagnostic in diagnostics)


def test_unknown_processor_suggests_a_known_one() -> None:
    _catalog_, diagnostics = _catalog(_SOURCE.replace("[acme::fast]", "[acme::fats]"))

    assert diagnostics[0].help == "did you mean 'acme::fast'?"


def test_processors_name_existing_machine_profiles(catalog: Catalog, machine_profiles) -> None:
    for processor in catalog.processors.values():
        assert set(processor.profiles) <= set(machine_profiles), processor.name


def test_cpp_takes_the_compiler_option_before_the_profile() -> None:
    detection = cpp_processor_detection(
        (
            Processor(
                "acme",
                "fast",
                profiles=("quick-one",),
                backends={"cpp": BackendProcessorMarkers(("__acme_fast__",))},
            ),
            Processor(
                "acme",
                "slow",
                backends={"cpp": BackendProcessorMarkers(("__acme_slow__",))},
            ),
        )
    )

    assert detection.splitlines() == [
        "#  if defined(__acme_fast__)",
        "#    define TSL_PROCESSOR_ACME_FAST 1",
        "#  elif defined(__acme_slow__)",
        "#    define TSL_PROCESSOR_ACME_SLOW 1",
        "#  elif defined(TSL_PROFILE_QUICK_ONE)",
        "#    define TSL_PROCESSOR_ACME_FAST 1",
        "#  endif",
    ]


@pytest.fixture(scope="module")
def compress_store_project(data_root: Path, machine_profiles_path: Path):
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["compress_store"],
        profiles=["avx2", "skylake", "icelake_rockerlake"],
        type_tags=["si32"],
        backends=["cpp", "rust"],
        test_harness=True,
    )
    assert not has_errors(result.diagnostics)
    return result


def _artifacts(result) -> dict[str, str]:
    return {item.logical_path: item.content for item in result.artifacts.artifacts}


def test_generated_code_chooses_the_tailored_version_at_compile_time(
    compress_store_project,
) -> None:
    artifacts = _artifacts(compress_store_project)

    cpp = artifacts["cpp/include/tsl_skylake.hpp"]
    assert '#include "tsl_processor.hpp"' in cpp
    choice = cpp.index("struct compress_store_for_processor {")
    named = cpp.index("#if defined(TSL_PROCESSOR_INTEL_CASCADE_LAKE)", choice)
    selector = cpp.index("struct compress_store_selector {", named)
    assert "compress_store_variant::compress_into_memory" in cpp[named:selector]
    # A measured policy specializes the selector and so wins over the processor.
    assert (
        "value = compress_store_for_processor<Vec, Aligned>::value;"
        in cpp[selector : selector + 200]
    )

    rust = artifacts["rust/src/tsl_avx2.rs"]
    condition = ", ".join(f'tsl_processor = "amd::zen{n}"' for n in (1, 2, 3, 4))
    assert f"#[cfg(any({condition}))]" in rust
    assert f"#[cfg(not(any({condition})))]" in rust
    assert '("amd::zen4", &["znver4"])' in artifacts["rust/build.rs"]


def test_each_distinct_choice_is_tested_once_under_its_processor(
    compress_store_project,
) -> None:
    artifacts = _artifacts(compress_store_project)
    named = {
        path: content
        for path, content in artifacts.items()
        if path.startswith("cpp/tests/values_") and ("amd" in path or "intel" in path)
    }

    assert set(named) == {
        "cpp/tests/values_avx2_amd_zen1.cpp",
        # skylake makes the same choices as icelake_rockerlake.
        "cpp/tests/values_icelake_rockerlake_intel_cascade_lake.cpp",
    }
    for path, content in named.items():
        macro = "AMD_ZEN1" if "amd" in path else "INTEL_CASCADE_LAKE"
        assert f"#define TSL_PROCESSOR_{macro} 1\n#include <tsl.hpp>" in content
        assert "tsl::compress_store<" in content

    assert compress_store_project.rendered is not None
    verified = {
        (backend.backend_id, profile.profile_name): profile.processors
        for backend in compress_store_project.rendered.verify.backends
        for profile in backend.profiles
    }
    assert verified["rust", "avx2"] == ("amd::zen1",)
    assert verified["rust", "icelake_rockerlake"] == ("intel::cascade_lake",)
    assert verified["rust", "skylake"] == ()


def test_measured_default_wins_over_the_processor(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["mul"],
        profiles=["sse2"],
        type_tags=["si8"],
        backends=["cpp"],
    )
    assert result.rendered is not None
    profile = result.rendered.benchmarks.profile("cpp", "sse2")
    assert profile is not None
    candidate_set = profile.candidate_sets[0]
    assert '"default"' not in _render_policy_branch(candidate_set)
    spec = candidate_set.specialization
    tailored = replace(
        candidate_set,
        specialization=replace(
            spec,
            variant_bodies=tuple(
                replace(variant, tailored_for=("amd::zen1",))
                for variant in spec.variant_bodies
            ),
        ),
    )

    branch = _render_policy_branch(tailored)

    assert 'decision.selected == "default"' in branch
    assert "mul_variant::default_;" in branch


def test_build_shows_the_processor_that_it_took(compress_store_project) -> None:
    artifacts = _artifacts(compress_store_project)

    assert (
        '#elif defined(TSL_PROCESSOR_AMD_ZEN4)\n#  define TSL_PROCESSOR_NAME "amd::zen4"'
        in artifacts["cpp/include/tsl_processor.hpp"]
    )
    assert "active_processor = TSL_PROCESSOR_NAME;" in artifacts["cpp/include/tsl_avx2.hpp"]
    assert (
        'pub const ACTIVE_PROCESSOR: &str = if cfg!(tsl_processor = "amd::zen1") '
        '{ "amd::zen1" } else if'
    ) in artifacts["rust/src/tsl_avx2.rs"]
    # CMake suggests only names that change a choice in the profile.
    cmake = artifacts["cpp/CMakeLists.txt"]
    assert (
        'set(_TSL_TAILORED_PROCESSORS_avx2 "amd::zen1" "amd::zen2" "amd::zen3" '
        '"amd::zen4")'
    ) in cmake
    assert (
        'set(_TSL_TAILORED_PROCESSORS_skylake "intel::cascade_lake" '
        '"intel::sapphire_rapids")'
    ) in cmake


def test_cmake_accepts_only_known_processors(compress_store_project) -> None:
    cmake = _artifacts(compress_store_project)["cpp/CMakeLists.txt"]

    assert 'set(TSL_PROCESSOR "" CACHE STRING' in cmake
    assert '"amd::zen4"' in cmake
    assert "Unknown TSL_PROCESSOR='${TSL_PROCESSOR}'" in cmake


def test_overloaded_primitives_cannot_have_tailored_variants(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["shift_left"],
        profiles=["sse2"],
        backends=["cpp"],
    )
    profile = result.emitted_profiles[0]
    assert validate_tailored_shapes((profile,), "cpp") == ()
    by_primitive = {
        name: tuple(
            replace(
                spec,
                variant_bodies=tuple(
                    replace(variant, tailored_for=("amd::zen1",))
                    for variant in spec.variant_bodies
                ),
            )
            for spec in specializations
        )
        for name, specializations in profile.specializations("cpp").items()
        if name == "shift_left"
    }
    tailored = EmittedProfile(
        profile.profile,
        {"cpp": by_primitive},
        profile.extensions,
        profile.profile_family,
        profile.processors,
        immediate_split_names=frozenset(),
    )

    (diagnostic,) = validate_tailored_shapes((tailored,), "cpp")

    assert diagnostic.code == "TSL-BACKEND-UNSUPPORTED-TAILORED-VARIANT"
    assert "because it has overloads" in diagnostic.message

"""The generated value-correctness tests build and pass (opt-in `run_value_tests`).

Separate from `test_build_verify` (which only compiles the substrate): value testing builds
and runs the extra `tsl_values` binary, so it is gated behind ``run_value_tests=True`` and kept
to a focused primitive/profile set to bound its cost.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import shutil

import pytest

from tslc.api import generate_project, verify_project, write_artifacts
from tslc.catalog.builder import CatalogBuilder
from tslc.catalog.model import TestComparison as CaseComparison
from tslc.catalog.preconditions import PreconditionErrorKind
from tslc.compiler_assets import load_default_tsl_grammar
from tslc.diagnostics import has_errors
from tslc.sources import SourceLoader
from tslc.syntax.parser import TslParser
from tslc.value_tests.coverage import parity_gaps
from tslc.output.verify_model import BackendToolchain

pytestmark = pytest.mark.generated_build


def _assert_value_tests_ran(report, *, backends: tuple[str, ...]) -> None:
    assert report.skipped == (), report.skipped
    assert report.diagnostics == (), report.diagnostics
    steps = {
        (command.command.backend_id, command.command.profile_name, command.command.step)
        for command in report.commands
    }
    missing = [
        backend
        for backend in backends
        if not any(step_backend == backend and step == "test" for step_backend, _, step in steps)
    ]
    assert not missing, (missing, steps)


@pytest.mark.parametrize(
    ("clangxx", "expected_capability_value"),
    (
        (Path("/usr/bin/clang++-21"), ""),
        (Path("/usr/bin/clang++-22"), "1"),
    ),
    ids=("clang21-fallback", "clang22-elementwise-clzg"),
)
def test_clang_lzc_value_tests_build_and_pass(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
    clangxx: Path,
    expected_capability_value: str,
) -> None:
    sde = Path("/opt/intel-sde/sde64")
    if not clangxx.is_file() or not sde.exists():
        pytest.skip(
            f"Clang lzc value gate needs {clangxx} and Intel SDE"
        )

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["lzc"],
        profiles=["sse2"],
        backends=("cpp",),
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    clang_headers = "\n".join(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path.endswith("_clang.hpp")
    )
    assert "#if TSL_COMPILER_HAS_ELEMENTWISE_CLZG" in clang_headers
    assert "__builtin_elementwise_clzg" in clang_headers
    assert "binary_or<" in clang_headers
    cmake = next(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path == "cpp/CMakeLists.txt"
    )
    assert "check_cxx_source_compiles" in cmake
    assert "__builtin_elementwise_clzg" in cmake
    assert (
        "TSL_COMPILER_HAS_ELEMENTWISE_CLZG=$<BOOL:"
        "${TSL_COMPILER_HAS_ELEMENTWISE_CLZG}>"
    ) in cmake
    clang_width_cases = {
        case.case_name
        for profile in result.rendered.value_tests.profiles
        for case in profile.cases
        if case.call_name == "lzc" and "_clang_v" in case.case_name
    }
    assert {
        "lzc_ui32_clang_v128_clang_edge",
        "lzc_ui32_clang_v256_clang_edge",
        "lzc_ui32_clang_v512_clang_edge",
    } <= clang_width_cases
    clang_extensions = {
        case.differential.hardware_extension
        for profile in result.rendered.value_tests.profiles
        for case in profile.cases
        if case.call_name == "lzc"
        and case.case_name in clang_width_cases
        and case.differential is not None
        and case.differential.hardware_extension.startswith("clang_v")
    }
    assert clang_extensions == {
        "clang_v128",
        "clang_v256",
        "clang_v512",
        "clang_v128_bool",
        "clang_v256_bool",
        "clang_v512_bool",
    }

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(
        tmp_path,
        result.rendered.verify,
        toolchains={
            "cpp": BackendToolchain.create(compiler=str(clangxx))
        },
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp",))
    configure = next(
        command
        for command in report.commands
        if command.command.backend_id == "cpp"
        and command.command.step == "configure"
    )
    assert (
        f"TSL compiler capability elementwise_clzg = {expected_capability_value}"
        in configure.stdout
    )


def test_golden_value_tests_build_and_pass(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    sde = Path("/opt/intel-sde/sde64")
    if not sde.exists():
        pytest.skip("x86 value-test gate needs /opt/intel-sde/sde64")

    # Golden cases run against the generic software reference: vector results (`add`/`sub`/the
    # cross-lane `conflict`) read back as arrays, a mask result (`equal`) read as the reference's
    # integer-bitset mask.
    # `test_harness` also pulls in the vector<->array round-trip so the differential cases
    # (hardware avx2 vs the generic reference at the same lane count) are emitted and run.
    # This focused gate stays C++ only to keep the inner value-test smoke cheap; full-corpus Rust
    # value execution is covered below.
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=[
            "add",
            "sub",
            "conflict",
            "equal",
            "store",
            "hadd",
            "shift_right_imask",
            "shift_left",
            "shift_left_imask",
        ],
        profiles=["avx2"],
        backends=("cpp",),
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp",))


def test_neg_bit_exact_value_tests_build_and_pass(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    sde = Path("/opt/intel-sde/sde64")
    assert sde.exists(), "x86 value-test gate needs /opt/intel-sde/sde64"

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["neg"],
        profiles=["avx2"],
        backends=("cpp", "rust"),
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    exact_cases = [
        case
        for profile in result.rendered.value_tests.profiles
        for case in profile.cases
        if case.call_name == "neg"
        and case.type_tag in {"f32", "f64"}
        and case.expectation.comparison is CaseComparison.BITWISE
    ]
    assert exact_cases
    assert {case.kind for case in exact_cases} == {"generic_golden", "differential"}

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp", "rust"))


def test_wrapping_shift_value_tests_build_and_pass(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    sde = Path("/opt/intel-sde/sde64")
    assert sde.exists(), "x86 value-test gate needs /opt/intel-sde/sde64"

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["shift_left_wrapping", "shift_right_wrapping"],
        profiles=["avx2"],
        backends=("cpp", "rust"),
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    wrapping_cases = [
        case
        for profile in result.rendered.value_tests.profiles
        for case in profile.cases
        if case.call_name in {"shift_left_wrapping", "shift_right_wrapping"}
    ]
    assert wrapping_cases
    assert {case.kind for case in wrapping_cases} == {
        "generic_golden",
        "differential",
        "scalar_vector",
    }
    assert {case.type_tag for case in wrapping_cases} >= {
        "si8",
        "si16",
        "ui8",
        "ui32",
        "ui64",
    }

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp", "rust"))


def test_runtime_lane_mutation_value_tests_build_and_pass(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    sde = Path("/opt/intel-sde/sde64")
    assert sde.exists(), "x86 value-test gate needs /opt/intel-sde/sde64"

    primitives = ["extract_value_at", "insert_value_at", "set_mask_lane"]
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=primitives,
        profiles=["avx2", "skylake"],
        backends=("cpp", "rust"),
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    cases = [
        case
        for profile in result.rendered.value_tests.profiles
        for case in profile.cases
        if case.call_name in set(primitives)
    ]
    assert cases
    assert {case.call_name for case in cases} == set(primitives)
    assert {case.kind for case in cases} == {
        "checked_precondition",
        "differential",
        "mask_result",
        "scalar_result",
        "scalar_vector",
    }
    assert {
        case.call_name for case in cases if case.kind == "differential"
    } == set(primitives)
    assert {case.type_tag for case in cases if case.call_name != "set_mask_lane"} == {
        "f32",
        "f64",
        "si8",
        "si16",
        "si32",
        "si64",
        "ui8",
        "ui16",
        "ui32",
        "ui64",
    }

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp", "rust"))


def test_rust_valid_placeholder_paths_build_and_pass(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    sde = Path("/opt/intel-sde/sde64")
    if not sde.exists():
        pytest.skip("x86 value-test gate needs /opt/intel-sde/sde64")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["set_undef", "set_zero", "set1", "from_array", "to_array"],
        profiles=["scalar", "avx2"],
        backends=("rust",),
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    rust_sources = "\n".join(
        artifact.content
        for artifact in result.artifacts.artifacts
        if artifact.logical_path.startswith("rust/")
        and artifact.logical_path.endswith(".rs")
    )
    assert "MaybeUninit" not in rust_sources
    assert "assume_init" not in rust_sources
    assert "invalid_value" not in rust_sources
    assert "use tsl::tsl_target_fallback::*;" in rust_sources
    assert "use tsl::tsl_scalar::*;" not in rust_sources

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("rust",))


def test_sse_integer_differential_round_trip_builds_and_passes(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    sde = Path("/opt/intel-sde/sde64")
    if not sde.exists():
        pytest.skip("x86 value-test gate needs /opt/intel-sde/sde64")

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["abs"],
        profiles=["sse2"],
        type_tags=("ui8", "ui16", "ui64"),
        backends=("cpp", "rust"),
        test_harness=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    for backend in ("cpp", "rust"):
        differential_types = {
            case.type_tag
            for profile in result.rendered.value_tests.profiles_for(backend)
            for case in profile.cases
            if case.call_name == "abs"
            and case.differential is not None
            and case.differential.hardware_extension == "sse"
        }
        assert differential_types == {"ui8", "ui16", "ui64"}

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp", "rust"))


def test_neon_native_arithmetic_bitwise_extract_and_cast_value_tests_build_and_pass(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    """Native ARM coverage beyond `add`: arithmetic, bitwise, extract, and cast tests run."""

    zig = Path("/opt/zig/zig")
    qemu = shutil.which("qemu-aarch64")
    assert zig.exists(), "C++/Rust NEON QEMU value-test gate needs /opt/zig/zig"
    assert qemu is not None, "C++/Rust NEON QEMU value-test gate needs qemu-aarch64"

    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=[
            "sub",
            "mul",
            "binary_and",
            "extract_value",
            "cast",
            "shift_right_imask",
            "shift_left_imask",
        ],
        profiles=["neon"],
        backends=("cpp", "rust"),
        test_harness=True,
        value_test_warnings=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(
        tmp_path,
        result.rendered.verify,
        toolchains={
            "cpp": BackendToolchain.create(
                compiler=(str(zig), "c++"),
                target="aarch64-linux-musl",
            )
        },
        runner_paths={"qemu-aarch64": qemu},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp", "rust"))


def test_sve_runtime_semantics_and_checked_failures_build_and_pass(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    compiler = Path("/usr/bin/aarch64-linux-gnu-g++")
    qemu = shutil.which("qemu-aarch64")
    if not compiler.is_file() or qemu is None:
        pytest.skip("SVE value gate needs aarch64-linux-gnu-g++ and qemu-aarch64")

    primitives = (
        "convert_lanes",
        "extract_value_at",
        "gather",
        "gather_narrow_partial",
        "insert_value_at",
        "load",
        "scatter",
        "set_mask_lane",
        "store",
    )
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=primitives,
        profiles=("sve",),
        backends=("cpp",),
        test_harness=True,
        value_test_warnings=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    cases = tuple(
        case
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
        if case.function_name.startswith("test_scalable_sve_")
    )
    assert {
        "scalable_indexed_load",
        "scalable_indexed_store",
        "scalable_mask_lane",
        "scalable_repr_cast",
        "scalable_scalar_result",
        "scalable_scalar_vector",
    } <= {case.kind for case in cases}
    checked_errors = {
        case.checked_precondition.error
        for case in cases
        if case.checked_precondition is not None
    }
    assert {
        PreconditionErrorKind.INDEX_OUT_OF_BOUNDS,
        PreconditionErrorKind.LANE_COUNT_MISMATCH,
        PreconditionErrorKind.MISALIGNED,
    } <= checked_errors

    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics
    report = verify_project(
        tmp_path,
        result.rendered.verify,
        toolchains={
            "cpp": BackendToolchain.create(
                compiler=str(compiler),
                target="aarch64-linux-gnu",
            )
        },
        runner_paths={"qemu-aarch64": qemu},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp",))


def test_shift_imask_value_tests_cover_x86_arm_and_oneapi(
    data_root: Path,
    machine_profiles_path: Path,
    tmp_path: Path,
) -> None:
    """Integral-mask shift cases run on SDE/QEMU and build under icpx OneAPI."""

    zig = Path("/opt/zig/zig")
    qemu = shutil.which("qemu-aarch64")
    sde = Path("/opt/intel-sde/sde64")
    icpx = Path("/opt/intel/oneapi/compiler/2025.0/bin/icpx")
    assert sde.exists(), "x86 value-test gate needs /opt/intel-sde/sde64"
    assert zig.exists(), "ARM value-test gate needs /opt/zig/zig"
    assert qemu is not None, "ARM value-test gate needs qemu-aarch64"
    assert icpx.exists(), "OneAPI FPGA compile-mode gate needs icpx"

    x86_result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["shift_right_imask", "shift_left_imask"],
        profiles=["avx2", "skylake-oneapi"],
        backends=("cpp",),
        test_harness=True,
        value_test_warnings=True,
    )
    assert x86_result.diagnostics == (), x86_result.diagnostics
    assert x86_result.rendered is not None
    coverage = x86_result.rendered.value_tests.coverage
    blocking = [
        entry
        for entry in coverage
        if entry.status
        in {"missing_authored_tests", "authored_unplanned", "backend_unsupported"}
    ]
    assert not blocking
    assert {
        (entry.backend_id, entry.profile_name, entry.case_name)
        for entry in coverage
        if entry.status == "emitted"
    } >= {
        ("cpp", "avx2", "shift_right_imask_ui32_basic"),
        ("cpp", "skylake-oneapi", "shift_right_imask_ui32_basic"),
        ("cpp", "avx2", "shift_right_imask_ui32_width"),
        ("cpp", "skylake-oneapi", "shift_right_imask_ui32_width"),
        ("cpp", "avx2", "shift_left_imask_ui32_basic"),
        ("cpp", "skylake-oneapi", "shift_left_imask_ui32_basic"),
        ("cpp", "avx2", "shift_left_imask_ui32_width"),
        ("cpp", "skylake-oneapi", "shift_left_imask_ui32_width"),
    }

    x86_root = tmp_path / "x86"
    write_report = write_artifacts(x86_result.artifacts, x86_root)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    x86_report = verify_project(
        x86_root,
        x86_result.rendered.verify,
        runner_paths={"sde": str(sde)},
        tool_paths={"oneapi-cpp": str(icpx)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(x86_report, backends=("cpp",))

    neon_result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["shift_right_imask", "shift_left_imask"],
        profiles=["neon"],
        backends=("cpp",),
        test_harness=True,
        value_test_warnings=True,
    )
    assert neon_result.diagnostics == (), neon_result.diagnostics
    assert neon_result.rendered is not None
    neon_coverage = neon_result.rendered.value_tests.coverage
    blocking = [
        entry
        for entry in neon_coverage
        if entry.status
        in {"missing_authored_tests", "authored_unplanned", "backend_unsupported"}
    ]
    assert not blocking
    assert {
        (entry.backend_id, entry.profile_name, entry.case_name)
        for entry in neon_coverage
        if entry.status == "emitted"
    } >= {
        ("cpp", "neon", "shift_right_imask_ui32_basic"),
        ("cpp", "neon", "shift_right_imask_ui32_width"),
        ("cpp", "neon", "shift_left_imask_ui32_basic"),
        ("cpp", "neon", "shift_left_imask_ui32_width"),
    }

    neon_root = tmp_path / "neon"
    write_report = write_artifacts(neon_result.artifacts, neon_root)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    neon_report = verify_project(
        neon_root,
        neon_result.rendered.verify,
        toolchains={
            "cpp": BackendToolchain.create(
                compiler=(str(zig), "c++"),
                target="aarch64-linux-musl",
            )
        },
        runner_paths={"qemu-aarch64": qemu},
        run_value_tests=True,
    )
    _assert_value_tests_ran(neon_report, backends=("cpp",))


def test_value_full_corpus_avx2_coverage_is_complete(
    data_root: Path, machine_profiles_path: Path
) -> None:
    """Every planned full-corpus C++ AVX2 value case is emitted or compile-only."""

    result = _full_corpus_cpp_avx2(data_root, machine_profiles_path)
    assert result.rendered is not None
    plan = result.rendered.value_tests
    blocking = [
        entry
        for entry in plan.coverage
        if entry.status
        in {"missing_authored_tests", "authored_unplanned", "backend_unsupported"}
    ]
    assert not blocking
    store_mask_repr_cases = {
        entry.case_name
        for entry in plan.coverage
        if entry.primitive_name == "store_mask_repr"
        and entry.status == "emitted"
        and entry.case_name is not None
    }
    assert {
        "store_mask_repr_ui32_aligned_true_mask_words",
        "store_mask_repr_ui32_aligned_false_mask_words",
        "store_mask_repr_f32_aligned_true_mask_words",
    } <= store_mask_repr_cases
    word_cases = {
        case.case_name: case
        for profile in plan.profiles
        for case in profile.cases
        if case.call_name == "store_mask_repr"
    }
    assert word_cases[
        "store_mask_repr_f32_aligned_true_mask_words"
    ].target.type_tag == "ui32"
    assert any(entry.status == "compile_only_emitted" for entry in plan.coverage)
    assert len(plan.coverage) >= 1000


def test_value_full_corpus_avx2_rust_parity_inventory_is_explicit(
    data_root: Path, machine_profiles_path: Path
) -> None:
    """Rust and C++ full-corpus AVX2 value-test inventories are in parity."""

    result = _full_corpus_avx2(data_root, machine_profiles_path, backends=("cpp", "rust"))
    assert result.rendered is not None
    plan = result.rendered.value_tests
    status_counts = Counter((entry.backend_id, entry.status) for entry in plan.coverage)

    assert status_counts[("cpp", "missing_authored_tests")] == 0
    assert status_counts[("cpp", "authored_unplanned")] == 0
    assert status_counts[("cpp", "backend_unsupported")] == 0
    assert status_counts[("rust", "missing_authored_tests")] == 0
    assert status_counts[("rust", "authored_unplanned")] == 0
    assert status_counts[("rust", "backend_unsupported")] == 0
    assert status_counts[("rust", "compile_only_emitted")] == 1
    # The only intentional inventory difference is the C++-only Clang cases.
    # Rust does not expose the compiler-builtin extension family, so those cases
    # have no Rust specialization to plan.
    overlay_only = parity_gaps(plan.coverage, ("cpp", "rust"))
    assert {
        (entry.primitive_name, entry.case_name)
        for entry in overlay_only
    } == {
        ("concat", "concat_si32_clang_v128_to_clang_v256_concat_clang"),
        ("extract", "extract_f64_clang_v512_to_clang_v256_clang_high"),
        ("extract", "extract_si32_clang_v256_to_clang_v128_clang_low"),
        ("extract", "extract_si32_clang_v512_to_clang_v128_clang_high"),
        (
            "extract_imask",
            "extract_imask_ui32_clang_v256_to_clang_v128_clang",
        ),
        ("insert", "insert_f64_clang_v128_to_clang_v512_clang_middle"),
        ("insert", "insert_f64_clang_v256_to_clang_v512_clang_high"),
        ("insert", "insert_si32_clang_v128_to_clang_v256_clang_low"),
        (
            "insert_imask",
            "insert_imask_ui32_clang_v128_to_clang_v256_clang",
        ),
        (
            "interleave_lo",
            "interleave_lo_si32_clang_v512_clang_wide",
        ),
        ("lzc", "lzc_ui32_clang_v128_clang_edge"),
        ("lzc", "lzc_ui32_clang_v256_clang_edge"),
        ("lzc", "lzc_ui32_clang_v512_clang_edge"),
        (
            "load_mask_repr",
            "load_mask_repr_ui32_clang_v256_aligned_false_mask_clang_words",
        ),
        (
            "permute_lanes",
            "permute_lanes_si32_clang_v512_bool_index_ui32_clang_bool_mask_wide_reverse",
        ),
        (
            "permute_lanes",
            "permute_lanes_si32_clang_v512_index_ui32_clang_wide_reverse",
        ),
        (
            "permute_lanes",
            "permute_lanes_si32_clang_v512_clang_wide_reverse",
        ),
        (
            "resize_down",
            "resize_down_si32_clang_v512_to_clang_v128_low_clang",
        ),
        (
            "resize_up_undef",
            "resize_up_undef_si32_clang_v128_to_clang_v512_undef_clang",
        ),
        (
            "resize_up_zero",
            "resize_up_zero_si32_clang_v128_to_clang_v512_zero_clang",
        ),
        ("reverse", "reverse_si32_clang_v512_clang_wide"),
        (
            "to_integral",
            "to_integral_f64_clang_v128_bool_clang_boolean_edge",
        ),
        ("to_integral", "to_integral_f64_clang_v128_clang_edge"),
        (
            "to_integral",
            "to_integral_ui8_clang_v512_bool_clang_boolean_wide_edge",
        ),
        ("to_integral", "to_integral_ui8_clang_v512_clang_wide_edge"),
        (
            "to_mask",
            "to_mask_f64_clang_v128_bool_clang_boolean_padding_edge",
        ),
        ("to_mask", "to_mask_f64_clang_v128_clang_padding_edge"),
        (
            "to_mask",
            "to_mask_ui8_clang_v512_bool_clang_boolean_wide_edge",
        ),
        ("to_mask", "to_mask_ui8_clang_v512_clang_wide_edge"),
        (
            "trim_imask",
            "trim_imask_f64_clang_v128_bool_clang_boolean_padding_edge",
        ),
        ("trim_imask", "trim_imask_f64_clang_v128_clang_padding_edge"),
    }
    assert all(
        len(entry.backend_statuses) == 1
        and entry.backend_statuses[0].backend_id == "cpp"
        and entry.backend_statuses[0].status == "emitted"
        for entry in overlay_only
    )
    assert status_counts[("rust", "emitted")] + len(overlay_only) == status_counts[
        ("cpp", "emitted")
    ]
    assert Counter(diagnostic.code for diagnostic in plan.diagnostics) == {}


def test_value_full_corpus_avx2_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    """Promoted value gate: the WHOLE corpus' golden + differential value tests pass on avx2
    (C++). A failure here is a real value regression (a lane mismatch) — or, rarely, a transient
    compiler failure under host load."""

    sde = Path("/opt/intel-sde/sde64")
    if not sde.exists():
        pytest.skip("x86 value-test gate needs /opt/intel-sde/sde64")

    result = _full_corpus_cpp_avx2(data_root, machine_profiles_path)
    assert not has_errors(result.diagnostics), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("cpp",))


def test_value_full_corpus_avx2_rust_builds(
    data_root: Path, machine_profiles_path: Path, tmp_path: Path
) -> None:
    """Rust runs the same full-corpus AVX2 authored value-test inventory as C++."""

    sde = Path("/opt/intel-sde/sde64")
    if not sde.exists():
        pytest.skip("x86 value-test gate needs /opt/intel-sde/sde64")

    result = _full_corpus_avx2(data_root, machine_profiles_path, backends=("rust",))
    assert result.diagnostics == (), result.diagnostics
    assert result.rendered is not None
    write_report = write_artifacts(result.artifacts, tmp_path)
    assert not has_errors(write_report.diagnostics), write_report.diagnostics

    report = verify_project(
        tmp_path,
        result.rendered.verify,
        runner_paths={"sde": str(sde)},
        run_value_tests=True,
    )
    _assert_value_tests_ran(report, backends=("rust",))


def _full_corpus_cpp_avx2(data_root: Path, machine_profiles_path: Path):
    result = _full_corpus_avx2(data_root, machine_profiles_path, backends=("cpp",))
    assert result.diagnostics == (), result.diagnostics
    return result


def _full_corpus_avx2(
    data_root: Path,
    machine_profiles_path: Path,
    *,
    backends: tuple[str, ...],
    ):
    documents = SourceLoader().load(tuple(sorted(data_root.rglob("*.tsl"))))
    catalog = CatalogBuilder().build(
        TslParser(load_default_tsl_grammar()).parse(documents.documents)
    ).catalog
    assert catalog is not None
    names = sorted({primitive.name for primitive in catalog.primitives})
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=names,
        profiles=["avx2"],
        backends=backends,
        test_harness=True,
        value_test_warnings=True,
    )
    assert not has_errors(result.diagnostics), result.diagnostics
    return result

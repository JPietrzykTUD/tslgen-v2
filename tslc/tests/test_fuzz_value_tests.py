"""Tests for differential-fuzz value-test generation (the generic-oracle fuzzer)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest

from cpp_value_sources import cpp_value_tests
from tslc.api import generate_project
from tslc.catalog.machine_profiles import MachineProfile
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.compiler_assets import RenderAssets
from tslc.value_tests import render_cpp, render_rust
from tslc.value_tests._case_differential import FUZZ_ITERATIONS, fuzz_seed
from tslc.value_tests._case_hardware_common import RUNTIME_VECTOR_BITS
from tslc.value_tests._render_cpp_fuzz import _conversion_fuzz, _differential_fuzz
from tslc.value_tests._render_rust_fuzz import _differential_fuzz as _rust_differential_fuzz
from tslc.value_tests.render_cpp import render_cpp_values_files
from tslc.value_tests.render_rust import render_rust_values_file
from tslc.value_tests.model import (
    ValueTestCasePlan,
    ValueTestDifferential,
    ValueTestIndex,
    ValueTestInvocation,
    ValueTestProfilePlan,
    ValueTestRuntimeLength,
)


def _plan(
    *,
    result_kind: str = "v",
    call_name: str = "add",
    param_kinds: tuple[str, ...] = ("v", "v"),
    to_mask_name: str | None = None,
    nonzero_argument_index: int | None = None,
    lane_bit_count_argument_index: int | None = None,
) -> ValueTestCasePlan:
    return ValueTestCasePlan(
        kind="differential_fuzz",
        function_name="fuzz_diff_avx2_add_si32",
        case_name="add:fuzz",
        call_name=call_name,
        type_tag="si32",
        base_spelling="int32_t",
        lanes=8,
        invocation=ValueTestInvocation(
            result_kind=result_kind,
            param_kinds=param_kinds,
        ),
        differential=ValueTestDifferential(
            hardware_extension="avx2",
            from_array_name="from_array",
            to_array_name="to_array",
            to_integral_name="to_integral",
            to_mask_name=to_mask_name,
            nonzero_argument_index=nonzero_argument_index,
            lane_bit_count_argument_index=lane_bit_count_argument_index,
            fuzz_seed=12345,
            fuzz_iterations=256,
        ),
    )


# --------------------------------------------------------------------------- seed


def testfuzz_seed_is_stable_nonzero_and_distinct() -> None:
    assert fuzz_seed("fuzz_diff_avx2_add_si32") == fuzz_seed("fuzz_diff_avx2_add_si32")
    assert fuzz_seed("a") != fuzz_seed("b")
    assert fuzz_seed("a") != 0  # xorshift must not start at zero


# --------------------------------------------------------------------------- renderer


def test_fuzz_renderer_wires_oracle_and_detector() -> None:
    code = _differential_fuzz(_plan())
    # hardware path and generic oracle, same inputs
    assert "using Hw = tsl::simd<int32_t, tsl::avx2>;" in code
    assert "using Ref = tsl::simd<int32_t, tsl::generic<8>>;" in code
    assert "tsl::add<Hw>(" in code and "tsl::add<Ref>(" in code
    # runtime PRNG loop feeding both paths
    assert "for (std::size_t iter = 0; iter < 256" in code
    assert "tsl::test::fuzz_lane<int32_t>(rng, iter)" in code
    # the detector and a failing return that prints a reproducer
    assert 'tsl::test::check_match<int32_t>("fuzz_diff_avx2_add_si32"' in code
    assert "reproduce: fuzz iter" in code
    assert "return 1;" in code and "return 0;" in code


def test_fuzz_renderer_mask_result_uses_to_integral() -> None:
    code = _differential_fuzz(_plan(result_kind="m", call_name="equal", param_kinds=("v", "v")))
    assert "tsl::to_integral<Hw>(" in code
    assert "tsl::test::check_mask_match(" in code
    assert "typename Ref::mask_type ref =" in code


def test_fuzz_renderer_compares_both_mask_conversions() -> None:
    to_number = _differential_fuzz(
        _plan(
            result_kind="im",
            call_name="to_integral",
            param_kinds=("m",),
            to_mask_name="to_mask",
        )
    )
    assert "const std::uint64_t hw = static_cast<std::uint64_t>(tsl::to_integral<Hw>(hm0));" in to_number
    assert "const auto ref = tsl::to_integral<Ref>(rm0);" in to_number
    assert "tsl::test::check_mask_match(" in to_number

    to_mask = _differential_fuzz(
        _plan(result_kind="m", call_name="to_mask", param_kinds=("im",))
    )
    assert (
        "tsl::to_integral<Hw>(tsl::to_mask<Hw>("
        "static_cast<typename Hw::imask_type>(mask_bits0)))"
    ) in to_mask
    # The result is compared above the lanes too, so this shows that the noise there is dropped.
    assert "fuzz_mask(rng, iter);" in to_mask


def test_fuzz_renderer_handles_unary_arity() -> None:
    code = _differential_fuzz(_plan(call_name="abs", param_kinds=("v",)))
    assert "hin0" in code and "hin1" not in code  # exactly one input array


def test_fuzz_renderer_keeps_unmasked_participating_divisors_nonzero() -> None:
    code = _differential_fuzz(
        _plan(
            call_name="div",
            nonzero_argument_index=1,
        )
    )

    assert "if (v1 == static_cast<int32_t>(0)) v1 = static_cast<int32_t>(1);" in code


def test_fuzz_renderer_zeros_inactive_masked_divisors_without_evaluating_them() -> None:
    code = _differential_fuzz(
        _plan(
            call_name="div",
            param_kinds=("m", "v", "v"),
            to_mask_name="to_mask",
            nonzero_argument_index=2,
        )
    )

    assert "tsl::to_mask<Hw>" in code and "tsl::to_mask<Ref>" in code
    assert "tsl::div<Hw>(hm0, tsl::from_array<Hw>(hin0)" in code
    assert "((mask_bits0 >> i) & 1ULL) == 0" in code
    assert "v1 = static_cast<int32_t>(0);" in code
    assert "else if (v1 == static_cast<int32_t>(0))" in code


def test_fuzz_renderer_feeds_mask_operations_noisy_mask_bits() -> None:
    code = _differential_fuzz(
        _plan(
            result_kind="m",
            call_name="mask_binary_and",
            param_kinds=("m", "m"),
            to_mask_name="to_mask",
        )
    )

    assert code.count("fuzz_mask(rng, iter);") == 2
    assert "tsl::mask_binary_and<Hw>(hm0, hm1)" in code
    assert "tsl::mask_binary_and<Ref>(rm0, rm1)" in code
    assert "mask_bits0=" in code and "mask_bits1=" in code
    assert "lane %zu:" not in code  # no vector inputs to print


def test_fuzz_renderer_keeps_noisy_mask_bits_for_vector_results() -> None:
    code = _differential_fuzz(
        _plan(param_kinds=("m", "v", "v"), to_mask_name="to_mask")
    )

    assert "fuzz_mask(rng, iter);" in code


def test_fuzz_renderer_bounds_lane_bit_counts() -> None:
    code = _differential_fuzz(
        _plan(call_name="shift_right", lane_bit_count_argument_index=1)
    )

    assert "const int32_t v0 = tsl::test::fuzz_lane<int32_t>(rng, iter);" in code
    assert (
        "const int32_t v1 = static_cast<int32_t>("
        "tsl::test::fuzz_step(rng) % (8 * sizeof(int32_t)));"
    ) in code


def test_fuzz_renderer_draws_one_scalar_per_iteration() -> None:
    code = _differential_fuzz(
        _plan(
            call_name="shift_left",
            param_kinds=("v", "s"),
            lane_bit_count_argument_index=1,
        )
    )

    assert (
        "    const int32_t s1 = static_cast<int32_t>("
        "tsl::test::fuzz_step(rng) % (8 * sizeof(int32_t)));"
    ) in code
    assert "tsl::shift_left<Hw>(tsl::from_array<Hw>(hin0), s1)" in code
    assert "tsl::shift_left<Ref>(r0, s1)" in code


def test_fuzz_renderer_guards_memory_behind_a_store() -> None:
    code = _differential_fuzz(
        _plan(
            result_kind="void",
            call_name="compress_store",
            param_kinds=("m", "ptr", "v"),
            to_mask_name="to_mask",
        )
    )
    # Both destinations are twice the vector length and compared as a whole.
    assert "int32_t hw_out[16];" in code and "int32_t ref_out[16];" in code
    assert "hw_out[i] = ref_out[i] = static_cast<int32_t>(0x5A);" in code
    assert "tsl::compress_store<Hw>(hm0, hw_out + 0, " in code
    assert "hw_out, ref_out, 16)" in code


def test_fuzz_renderer_compares_mask_counts() -> None:
    code = _differential_fuzz(
        _plan(
            result_kind="usize",
            call_name="mask_population_count",
            param_kinds=("m",),
            to_mask_name="to_mask",
        )
    )

    assert "const std::size_t hw = tsl::mask_population_count<Hw>(hm0);" in code
    assert "tsl::test::check_scalar<std::size_t>(" in code


# --------------------------------------------------------------------------- integration


def _values_source(
    data_root: Path,
    machine_profiles_path: Path,
    *,
    fuzz: bool,
    primitives: tuple[str, ...] = ("add",),
    profile: str = "avx2",
) -> str:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=primitives,
        profiles=[profile],
        backends=["cpp"],
        test_harness=True,
        value_test_fuzz=fuzz,
    )
    assert not [d for d in result.diagnostics if d.severity == "error"]
    return cpp_value_tests(
        {artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts},
        profile,
    )


def test_fuzz_cases_emitted_only_when_enabled(
    data_root: Path, machine_profiles_path: Path
) -> None:
    with_fuzz = _values_source(data_root, machine_profiles_path, fuzz=True)
    without_fuzz = _values_source(data_root, machine_profiles_path, fuzz=False)
    assert "fuzz_diff_avx2_add_si32" in with_fuzz
    assert "fuzz_lane" in with_fuzz
    # default value-test generation is unchanged — no fuzz leaks in
    assert "fuzz_diff" not in without_fuzz
    assert "fuzz_lane" not in without_fuzz


def test_division_fuzz_uses_typed_divisor_binding_only_for_integer_slots(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["div"],
        profiles=["avx2"],
        backends=["cpp"],
        test_harness=True,
        value_test_fuzz=True,
    )
    assert result.rendered is not None
    cases = [
        case
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
        if case.kind == "differential_fuzz"
        and case.call_name in {"div", "div_mask", "div_maskz"}
    ]

    assert cases
    assert {
        (case.call_name, case.type_tag, case.differential.nonzero_argument_index)
        for case in cases
        if case.differential is not None and case.type_tag in {"si32", "f32"}
    } >= {
        ("div", "si32", 1),
        ("div_mask", "si32", 2),
        ("div_maskz", "si32", 2),
        ("div", "f32", None),
        ("div_mask", "f32", None),
        ("div_maskz", "f32", None),
    }


def test_fuzz_covers_masked_compares_and_mask_operations_on_native_predicates(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=[
            "less_than",
            "mask_binary_not",
            "mask_population_count",
            "to_vector",
            "tzc",
        ],
        profiles=["skylake"],
        backends=["cpp"],
        test_harness=True,
        value_test_fuzz=True,
    )
    assert result.rendered is not None
    cases = {
        (case.call_name, case.differential.hardware_extension, case.type_tag)
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
        if case.kind == "differential_fuzz" and case.differential is not None
    }

    assert cases >= {
        (name, extension, type_tag)
        for name in (
            "less_than_maskz",
            "mask_binary_not",
            "mask_population_count",
            "to_vector",
        )
        for extension in ("sse", "avx2", "avx512")
        for type_tag in ("ui8", "ui16", "ui32", "ui64")
    }
    # The result depends on the integral mask's width, so generic is no oracle for it.
    assert all(name != "tzc" for name, _extension, _type_tag in cases)


def test_compacted_stores_run_on_hardware_types(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["compress_store"],
        profiles=["avx2", "neon"],
        type_tags=["ui8"],
        backends=["cpp", "rust"],
        test_harness=True,
        value_test_fuzz=True,
    )
    assert result.rendered is not None
    content = {
        artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts
    }
    for profile, extensions in (("avx2", ("avx2", "sse")), ("neon", ("neon",))):
        values = cpp_value_tests(content, profile)
        for extension in extensions:
            assert f"int fuzz_diff_{extension}_compress_store_ui8_aligned_true()" in values
            assert f"int test_diff_{extension}_compress_store_ui8_" in values
            assert f"fn test_diff_{extension}_compress_store_ui8_" in content["rust/tests/values.rs"]
        # Without the alignment promise, the destination really is unaligned.
        assert "compress_store<Hw, true>(hm0, hw_out + 0, " in values
        assert "compress_store<Hw, false>(hm0, hw_out + 1, " in values
        assert "compress_store<Hw, false>(hm0, hw_out + 0, " not in values
    rust = content["rust/tests/values.rs"]
    assert "compress_store::<Hw, false>(hm0, hw_out.0[1..].as_mut_ptr(), " in rust
    assert "compress_store::<Hw, false>(hm0, hw_out.0[0..].as_mut_ptr(), " not in rust


def test_fuzz_bounds_only_counts_with_a_range_precondition(
    data_root: Path,
    machine_profiles_path: Path,
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=[
            "shift_left",
            "shift_left_wrapping",
            "shift_right",
            "shift_right_wrapping",
        ],
        profiles=["neon"],
        backends=["cpp"],
        test_harness=True,
        value_test_fuzz=True,
    )
    assert result.rendered is not None
    bounds = {
        (
            case.call_name,
            case.invocation.param_kinds[1],
            case.invocation.generic_defaults,
            case.differential.lane_bit_count_argument_index,
        )
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
        if case.kind == "differential_fuzz"
        and case.differential is not None
        and case.call_name.startswith("shift_")
        and "sImm" not in case.invocation.param_kinds
    }

    assert bounds == {
        item
        for count_kind in ("s", "v")
        for item in (
            ("shift_left", count_kind, (), 1),
            # Both fills are swept, not only the default.
            ("shift_right", count_kind, ("true",), 1),
            ("shift_right", count_kind, ("false",), 1),
            ("shift_left_wrapping", count_kind, (), None),
            ("shift_right_wrapping", count_kind, (), None),
        )
    }


def test_reductions_run_on_hardware_types(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["hadd", "hmax"],
        profiles=["avx2", "rvv"],
        backends=["cpp", "rust"],
        test_harness=True,
        value_test_fuzz=True,
    )
    assert result.rendered is not None

    def cases(
        backend_id: str, profile_name: str, kind: str
    ) -> dict[tuple[str, str], tuple[bool, bool]]:
        return {
            (case.call_name, case.type_tag): (
                case.expectation.either_zero,
                case.differential.exact_sum_inputs,
            )
            for profile in result.rendered.value_tests.profiles_for(backend_id)
            for case in profile.cases
            if profile.profile_name == profile_name
            and case.kind == kind
            and case.differential is not None
            and case.differential.hardware_extension == "avx2"
        }

    fuzzed = cases("cpp", "avx2", "differential_fuzz")
    # The declared floating rules leave the sign of a zero maximum and the order
    # of a sum open. Integers have neither question.
    assert fuzzed[("hmax", "f32")] == fuzzed[("hmax_mask", "f64")] == (True, False)
    assert fuzzed[("hadd", "f32")] == fuzzed[("hadd_mask", "f64")] == (False, True)
    assert fuzzed[("hmax", "si32")] == fuzzed[("hadd", "si32")] == (False, False)
    values = cpp_value_tests(
        {artifact.logical_path: artifact.content for artifact in result.artifacts.artifacts},
        "avx2",
    )
    # Intel's compiler optimizes by default and does not finish these files in CI's time.
    prologue = values.split("\nnamespace {\n", 1)[0]
    assert (
        "#if defined(__INTEL_LLVM_COMPILER)\n#pragma clang optimize off\n#endif" in prologue
    )
    sum_fuzz = values.split("int fuzz_diff_avx2_hadd_f32()", 1)[1].split("\nint ", 1)[0]
    assert "tsl::test::fuzz_exact_summand<float>(rng)" in sum_fuzz
    assert "fuzz_lane<float>" not in sum_fuzz
    either = values.split("int test_hmax_f32_rule_mixed_zeros_x4()", 1)[1]
    assert either.split("\nint ", 1)[0].count(" + static_cast<float>(0);") == 2
    assert ("hmax", "f32") in cases("rust", "avx2", "differential")

    scalable = [
        case
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
        if profile.profile_name == "rvv" and case.kind == "scalable_scalar_result"
    ]
    # Tiling changes a sum, and every authored lane must fit the shortest register.
    assert {case.call_name for case in scalable} >= {"hmax", "hmax_mask"}
    assert not any(case.call_name.startswith("hadd") for case in scalable)
    assert all(
        case.lanes == 128 // SCALAR_TYPE_INFOS[case.type_tag].bit_width
        for case in scalable
        if case.call_name.startswith("hmax")
    )


def test_conversion_fuzz_compares_only_specified_results(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["cast", "convert_lanes"],
        profiles=["avx2"],
        backends=["cpp"],
        test_harness=True,
        value_test_fuzz=True,
    )
    assert result.rendered is not None
    cases = {
        case.function_name: case
        for profile in result.rendered.value_tests.profiles_for("cpp")
        for case in profile.cases
        if case.kind == "conversion_fuzz"
    }

    def conversion(name: str) -> tuple[int, int, bool]:
        differential = cases[f"fuzz_convert_{name}"].differential
        assert differential is not None and differential.conversion is not None
        fuzz = differential.conversion
        return fuzz.reference_lanes, fuzz.compared_lanes, fuzz.in_range_only

    # `cast` leaves out-of-range integers open, and its lane count follows the register width.
    assert conversion("avx2_cast_f64_to_si32") == (4, 4, True)
    assert conversion("sse_cast_f64_to_si32") == (4, 2, True)
    assert conversion("avx2_cast_ui8_to_si64") == (32, 4, False)
    assert conversion("avx2_cast_ui32_to_f32") == (8, 8, False)
    # `convert_lanes` defines every input and runs with both result representations.
    assert conversion("avx2_convert_lanes_f32_to_si32") == (8, 8, False)
    assert conversion("avx2_convert_lanes_f32_to_si32_register") == (8, 8, False)
    assert "fuzz_convert_avx2_convert_lanes_f32_to_si64_register" not in cases
    # A generic vector has at least 16 bytes, so four bytes cannot be one.
    assert "fuzz_convert_sse_convert_lanes_f32_to_si8" not in cases

    code = _conversion_fuzz(cases["fuzz_convert_sse_cast_f64_to_si32"])
    assert "using Ref = tsl::simd<double, tsl::generic<4>>;" in code
    assert "if (!tsl::test::in_integer_range<int32_t>(hin[i])) ref[i] = hw[i];" in code
    assert "in_integer_range" not in _conversion_fuzz(
        cases["fuzz_convert_avx2_convert_lanes_f32_to_si32"]
    )


def test_fuzz_covers_every_arith_type(data_root: Path, machine_profiles_path: Path) -> None:
    source = _values_source(data_root, machine_profiles_path, fuzz=True)
    for tag in ("si8", "si16", "si32", "si64", "ui8", "ui16", "ui32", "ui64", "f32", "f64"):
        assert f"fuzz_diff_avx2_add_{tag}" in source


def test_fuzz_iterations_constant_is_reasonable() -> None:
    assert FUZZ_ITERATIONS >= 64


# --------------------------------------------------------------- runtime register length


def _with_runtime_length(plan: ValueTestCasePlan) -> ValueTestCasePlan:
    assert plan.differential is not None
    return replace(
        plan,
        differential=replace(
            plan.differential,
            hardware_extension="sve",
            mask_from_bits_template="from_bits<{vec}>({mask_bits}, {authored_lanes}, {lanes})",
            runtime_length=ValueTestRuntimeLength(
                lanes_template="svcntb() / sizeof({base_type})",
                mask_check_template="check_bits<{vec}>({case_name}, {mask}, {expected_bits}, {lanes})",
                load_name="load",
                store_name="store",
            ),
        ),
    )


def test_runtime_length_runs_only_at_the_length_of_the_reference() -> None:
    code = _differential_fuzz(_with_runtime_length(_plan()))
    assert "if (static_cast<std::size_t>(svcntb() / sizeof(int32_t)) != 8) return 0;" in code
    assert "using Ref = tsl::simd<int32_t, tsl::generic<8>>;" in code
    # Such a register has no array type, so its lanes go through memory.
    assert "array_for" not in code
    assert "tsl::add<Hw>(tsl::load<Hw, false>(hin0.data()), tsl::load<Hw, false>(hin1.data()))" in code
    assert "tsl::store<Hw, false>(hw.data(), tsl::add<Hw>(" in code


def test_runtime_length_compares_a_mask_lane_by_lane() -> None:
    code = _differential_fuzz(
        _with_runtime_length(
            _plan(
                result_kind="m",
                call_name="mask_and",
                param_kinds=("m", "m"),
                to_mask_name="to_mask",
            )
        )
    )
    assert "typename Hw::mask_type hm0 = from_bits<Hw>(mask_bits0, 8, 8);" in code
    assert "auto hw = tsl::mask_and<Hw>(hm0, hm1);" in code
    assert (
        'check_bits<Hw>("fuzz_diff_avx2_add_si32", hw, static_cast<std::uint64_t>(ref), 8)'
        in code
    )
    assert "to_integral" not in code


@pytest.mark.parametrize("profile", ("sve", "rvv"))
def test_the_emulators_run_every_length_that_the_cases_compare(
    machine_profiles: Mapping[str, MachineProfile], profile: str
) -> None:
    runner = machine_profiles[profile].runner
    assert runner is not None
    lengths = (runner.vector_bits, *(variant.vector_bits for variant in runner.variants))
    assert lengths == RUNTIME_VECTOR_BITS


@pytest.mark.parametrize("profile", ("sve", "rvv"))
def test_functions_that_move_lanes_are_compared_at_every_runtime_length(
    data_root: Path, machine_profiles_path: Path, profile: str
) -> None:
    source = _values_source(
        data_root,
        machine_profiles_path,
        fuzz=True,
        primitives=("reverse", "expand_load", "load_mask_repr"),
        profile=profile,
    )
    for bits in RUNTIME_VECTOR_BITS:
        assert f"int fuzz_diff_{profile}_{bits}_reverse_ui8()" in source
        assert f"int test_diff_{profile}_{bits}_expand_load_f64" in source
        assert f"int test_diff_{profile}_{bits}_load_mask_repr_ui8" in source


# --------------------------------------------------------------------------- operand kinds


def _indexed_plan() -> ValueTestCasePlan:
    return replace(
        _plan(
            call_name="table_lookup",
            param_kinds=("v", "vidx", "v"),
        ),
        index=ValueTestIndex(
            type_tag="ui32", base_spelling="uint32_t", lanes=8, style="register"
        ),
    )


def test_fuzz_loops_draw_index_vectors_in_both_languages() -> None:
    cpp = _differential_fuzz(_indexed_plan())
    assert "using HwIndex = tsl::simd<uint32_t, tsl::avx2>;" in cpp
    assert (
        "tsl::table_lookup<Hw, HwIndex>(tsl::from_array<Hw>(hin0), "
        "tsl::from_array<HwIndex>(hindex), tsl::from_array<Hw>(hin1))"
    ) in cpp
    assert "tsl::table_lookup<Ref, RefIndex>(r0, rindex, r1)" in cpp
    rust = _rust_differential_fuzz(_indexed_plan())
    assert "table_lookup::<Ref, RefIndex>(r0, rindex, r1)" in rust
    assert "hindex[i] = value;" in rust


def test_fuzz_loops_bound_only_lane_indexes_that_must_exist() -> None:
    plan = _plan(
        result_kind="m",
        call_name="set_mask_lane",
        param_kinds=("m", "usize", "usize"),
        to_mask_name="to_mask",
    )
    assert plan.differential is not None
    plan = replace(
        plan, differential=replace(plan.differential, lane_index_argument_index=1)
    )
    cpp = _differential_fuzz(plan)
    assert "const std::size_t s1 = static_cast<std::size_t>(tsl::test::fuzz_step(rng) % 8);" in cpp
    assert "const std::size_t s2 = static_cast<std::size_t>(tsl::test::fuzz_step(rng) % 16);" in cpp
    rust = _rust_differential_fuzz(plan)
    assert "let s1 = (fuzz_step(&mut rng) % 8) as usize;" in rust
    assert "let s2 = (fuzz_step(&mut rng) % 16) as usize;" in rust


def test_fuzz_ignores_only_mask_bits_that_the_contract_leaves_open() -> None:
    plan = _plan(result_kind="im", call_name="shift_left_imask", param_kinds=("im", "usize"))
    assert plan.differential is not None
    open_bits = replace(plan, differential=replace(plan.differential, lane_bits_only=True))
    # A shift would bring bits from above the lanes into them.
    assert "fuzz_mask(rng, iter) & 0xFFULL;" in _differential_fuzz(open_bits)
    assert "fuzz_mask(rng, iter);" in _differential_fuzz(plan)
    assert "fuzz_mask(&mut rng, iteration) & 0xFF;" in _rust_differential_fuzz(open_bits)
    assert "fuzz_mask(&mut rng, iteration);" in _rust_differential_fuzz(plan)
    assert "& 0xFFULL;\n    const auto ref" in _differential_fuzz(open_bits)
    assert "& 0xFFULL;\n    const auto ref" not in _differential_fuzz(plan)
    assert ") as u64 & 0xFF;" in _rust_differential_fuzz(open_bits)
    assert ") as u64 & 0xFF;" not in _rust_differential_fuzz(plan)


def test_trim_imask_runs_with_bits_above_the_lanes(
    data_root: Path, machine_profiles_path: Path
) -> None:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["trim_imask"],
        profiles=["avx2"],
        type_tags=["ui64"],
        backends=["cpp", "rust"],
        test_harness=True,
        value_test_warnings=True,
        value_test_fuzz=True,
    )
    assert not result.diagnostics, result.diagnostics
    assert result.rendered is not None
    artifacts = {item.logical_path: item.content for item in result.artifacts.artifacts}
    for backend, suffix in (("cpp", ".cpp"), ("rust", ".rs")):
        source = "\n".join(
            content
            for path, content in artifacts.items()
            if path.startswith(f"{backend}/tests/values") and path.endswith(suffix)
        )
        assert "test_trim_imask_ui64_sse_padding_edge" in source
        start = source.index("fuzz_diff_sse_trim_imask_ui64")
        draw = next(line for line in source[start:].splitlines() if "fuzz_mask(" in line)
        assert "0x3" not in draw


def _hardware_cases(
    data_root: Path, machine_profiles_path: Path, primitives: list[str]
) -> dict[str, ValueTestCasePlan]:
    types = ["si16", "si32", "f32"]
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=primitives,
        profiles=["avx2"],
        type_tags=types,
        backends=["cpp", "rust"],
        test_harness=True,
        value_test_fuzz=True,
    )
    assert not [d for d in result.diagnostics if d.severity == "error"]
    assert result.rendered is not None
    names = {
        backend: {
            case.function_name: case
            for profile in result.rendered.value_tests.profiles_for(backend)
            for case in profile.cases
            # Rust has no types from the vector extension of Clang. Functions that only other
            # functions need may differ.
            if "clang_" not in case.function_name
            and case.type_tag in types
            and case.call_name in (*primitives, "shift_left_imm")
            and (case.differential is not None or case.representation is not None)
        }
        for backend in ("cpp", "rust")
    }
    assert names["cpp"].keys() == names["rust"].keys()
    return names["cpp"]


def test_immediates_constants_and_chunks_run_on_hardware_types(
    data_root: Path, machine_profiles_path: Path
) -> None:
    cases = _hardware_cases(
        data_root,
        machine_profiles_path,
        ["shift_left", "mod_imm", "sequence", "mask_true", "set_undef", "convert_up"],
    )

    def immediates(prefix: str) -> set[str]:
        return {name.removeprefix(prefix) for name in cases if name.startswith(prefix)}

    # Both ends of the declared range, and counts around the number of lanes.
    assert immediates("fuzz_diff_avx2_shift_left_imm_si32_imm_") == {
        "0", "1", "7", "8", "9", "27", "30", "31",
    }
    assert "0" not in immediates("fuzz_diff_avx2_mod_imm_si32_imm_")
    assert "test_diff_avx2_sequence_f32" in cases
    assert "test_diff_sse_mask_true_si16" in cases
    assert not [name for name in cases if "set_undef" in name]
    assert immediates("fuzz_convert_avx2_convert_up_si16_to_si32_chunk_") == {"0", "1"}


@pytest.mark.parametrize(("profile", "compared"), (("rvv512m2", True), ("rvv1024m4", False)))
def test_chunk_conversions_need_a_reference_of_the_same_length(
    data_root: Path, machine_profiles_path: Path, profile: str, compared: bool
) -> None:
    source = _values_source(
        data_root,
        machine_profiles_path,
        fuzz=True,
        primitives=("convert_up", "load_convert_up"),
        profile=profile,
    )
    # The generic chunk conversions end at 512 bits, other generic conversions take any length.
    assert (f"int fuzz_convert_{profile}_convert_up_si16_to_si32_chunk_1()" in source) is compared
    assert f"int fuzz_convert_{profile}_load_convert_up_si16_to_si32()" in source


def test_resized_registers_expect_lanes_of_their_operands(
    data_root: Path, machine_profiles_path: Path
) -> None:
    cases = _hardware_cases(
        data_root,
        machine_profiles_path,
        ["extract", "insert", "concat", "resize_up_zero", "resize_up_undef", "insert_imask"],
    )

    def expected(name: str) -> tuple[str, ...]:
        return cases[name].expectation.values

    assert expected("test_diff_avx2_extract_si32_to_sse_chunk_1") == ("5", "6", "7", "8")
    assert expected("test_diff_sse_insert_si32_to_avx2_chunk_1") == (
        "33", "34", "35", "36", "1", "2", "3", "4",
    )
    assert expected("test_diff_sse_concat_f32_to_avx2")[3:5] == ("4.0", "5.0")
    assert expected("test_diff_sse_resize_up_zero_si32_to_avx2") == (
        "1", "2", "3", "4", "0", "0", "0", "0",
    )
    # Only the lanes of the operand are defined.
    assert expected("test_diff_sse_resize_up_undef_si32_to_avx2") == ("1", "2", "3", "4")
    # Four lanes 0b1101 replace the upper half of 0b10010010.
    assert expected("test_diff_sse_insert_imask_si32_to_avx2_at_4") == (str(0b11010010),)


# --------------------------------------------------------------------------- Rust


def test_rust_fuzz_loop_draws_the_same_inputs_as_cpp() -> None:
    plan = _plan(
        call_name="div_mask",
        param_kinds=("m", "v", "v"),
        to_mask_name="to_mask",
        nonzero_argument_index=2,
    )
    code = _rust_differential_fuzz(plan)
    draws = [line.strip() for line in code.splitlines() if "&mut rng, iteration" in line]
    assert [line.split(":")[0].split(" =")[0] for line in draws] == [
        "let mask_bits0",
        "let v0",
        "let v1",
    ]
    assert "let mut rng: u64 = 12345;" in code and "for iteration in 0..256 {" in code
    # Lanes that the mask leaves out divide by zero, all others don't.
    assert "if mask_bit(mask_bits0, i) { v } else { 0 as int32_t }" in code
    assert "iteration {}, seed 12345, inputs" in code


def test_rust_fuzz_loop_checks_memory_behind_a_store() -> None:
    code = _rust_differential_fuzz(
        _plan(
            result_kind="void",
            call_name="compress_store",
            param_kinds=("m", "ptr", "v"),
            to_mask_name="to_mask",
        )
    )
    assert "struct Destination([int32_t; 16]);" in code
    assert "for i in 0..16 { assert!(hw_out.0[i].lane_eq(ref_out.0[i])" in code
    assert "fuzz_mask(&mut rng, iteration);" in code


def test_cpp_spreads_many_tests_over_files(
    render_assets: RenderAssets, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = tuple(
        replace(_plan(), function_name=f"fuzz_diff_avx2_add_si32_{number}") for number in range(3)
    )
    profile = ValueTestProfilePlan("cpp", "avx2", cases)
    (single,) = render_cpp_values_files(profile, render_assets)
    assert "values_part_" not in single
    monkeypatch.setattr(render_cpp, "_TESTS_PER_FILE", 2)
    main, part = render_cpp_values_files(profile, render_assets, processor_macro="TSL_PROCESSOR_X")
    assert main.count("int main() {") == 1 and "int main() {" not in part
    assert "int values_part_1();" in main and "  failures += values_part_1();" in main
    assert "int values_part_1() {" in part
    assert "failures += fuzz_diff_avx2_add_si32_2();" in part
    assert "fuzz_diff_avx2_add_si32_2" not in main
    # Both files must see the same version of the library.
    assert main.startswith("#define TSL_PROCESSOR_X 1") and part.startswith("#define TSL_PROCESSOR_X 1")


def test_rust_splits_many_tests_into_parts(
    render_assets: RenderAssets, monkeypatch: pytest.MonkeyPatch
) -> None:
    cases = tuple(
        replace(_plan(), function_name=f"fuzz_diff_avx2_add_si32_{number}") for number in range(3)
    )
    profiles = (ValueTestProfilePlan("rust", "avx2", cases),)
    assert "mod part_" not in render_rust_values_file(profiles, render_assets)
    monkeypatch.setattr(render_rust, "_TESTS_PER_PART", 2)
    source = render_rust_values_file(profiles, render_assets)
    assert source.count("mod part_") == 2
    last = source[source.index("mod part_1 {") :]
    assert "use super::*;" in last
    assert last.count("#[test]") == 1 and "fuzz_diff_avx2_add_si32_2()" in last

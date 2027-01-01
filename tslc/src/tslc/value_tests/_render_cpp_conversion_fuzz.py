"""Render the C++ loop that compares a hardware conversion with the generic one."""

from __future__ import annotations

from tslc.value_tests.model import ValueTestCasePlan
from tslc.value_tests.render_cpp_helpers import (
    hardware_array,
    hardware_length_guard,
    hardware_register,
    hardware_result,
)


def _conversion_fuzz(case: ValueTestCasePlan) -> str:
    differential = case.differential
    target = case.target
    assert differential is not None and differential.conversion is not None
    assert target is not None and target.base_spelling is not None
    conversion = differential.conversion
    base, to = case.base_spelling, target.base_spelling
    hardware = f"tsl::{differential.hardware_extension}"
    loads = case.invocation.param_kinds == ("cptr+",)
    chunk = case.invocation.immediate
    index = "" if chunk is None else f", {chunk}"
    operand = "hin.data()" if loads else hardware_register(case, "hin")
    reference_operand = "rin.data()" if loads else "rin"
    call = f"tsl::{case.call_name}<Hw, HwTo{index}>({operand})"
    if conversion.hardware_target:
        assert target.lanes is not None
        result = hardware
        store = hardware_result(case, "hw", call, target.lanes, vector="HwTo")
    else:
        result = f"tsl::generic<{target.lanes}>"
        store = f"typename HwTo::register_type hw = {call};"
    lines = [
        f"int {case.function_name}() {{",
        *hardware_length_guard(case),
        f"  using Hw = tsl::simd<{base}, {hardware}>;",
        f"  using HwTo = tsl::simd<{to}, {result}>;",
        f"  using Ref = tsl::simd<{base}, tsl::generic<{conversion.reference_lanes}>>;",
        f"  using RefTo = tsl::simd<{to}, "
        f"tsl::generic<{conversion.reference_target_lanes}>>;",
        f"  std::uint64_t rng = {differential.fuzz_seed}ULL;",
        f"  for (std::size_t iter = 0; iter < {differential.fuzz_iterations}; ++iter) {{",
        f"    {hardware_array(case, case.lanes)} hin;",
        "    typename Ref::register_type rin{};",
        f"    for (std::size_t i = 0; i < {case.lanes}; ++i) "
        f"hin[i] = rin[i] = tsl::test::fuzz_lane<{base}>(rng, iter);",
        f"    {store}",
        f"    typename RefTo::register_type ref = "
        f"tsl::{case.call_name}<Ref, RefTo{index}>({reference_operand});",
    ]
    if conversion.in_range_only:
        lines.append(
            f"    for (std::size_t i = 0; i < {conversion.compared_lanes}; ++i) "
            f"if (!tsl::test::in_integer_range<{to}>(hin[i])) ref[i] = hw[i];"
        )
    lines.extend(
        [
            f'    if (tsl::test::check_match<{to}>("{case.function_name}", hw, ref, '
            f"{conversion.compared_lanes}) != 0) {{",
            f'      std::fprintf(stderr, "  reproduce: fuzz iter %zu, seed '
            f'{differential.fuzz_seed}\\n    inputs:", iter);',
            f"      for (std::size_t i = 0; i < {case.lanes}; ++i) {{",
            '        std::fprintf(stderr, " ");',
            f"        tsl::test::print_lane<{base}>(hin[i]);",
            "      }",
            '      std::fprintf(stderr, "\\n");',
            "      return 1;",
            "    }",
            "  }",
            "  return 0;",
            "}",
        ]
    )
    return "\n".join(lines)


__all__ = ("_conversion_fuzz",)

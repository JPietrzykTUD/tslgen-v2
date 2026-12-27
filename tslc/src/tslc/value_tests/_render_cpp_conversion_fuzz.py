"""Render the C++ loop that compares a hardware conversion with the generic one."""

from __future__ import annotations

from tslc.value_tests.model import ValueTestCasePlan


def _conversion_fuzz(case: ValueTestCasePlan) -> str:
    differential = case.differential
    target = case.target
    assert differential is not None and differential.conversion is not None
    assert target is not None and target.base_spelling is not None
    conversion = differential.conversion
    base, to = case.base_spelling, target.base_spelling
    hardware = f"tsl::{differential.hardware_extension}"
    result = hardware if conversion.hardware_target else f"tsl::generic<{target.lanes}>"
    lines = [
        f"int {case.function_name}() {{",
        f"  using Hw = tsl::simd<{base}, {hardware}>;",
        f"  using HwTo = tsl::simd<{to}, {result}>;",
        f"  using Ref = tsl::simd<{base}, tsl::generic<{conversion.reference_lanes}>>;",
        f"  using RefTo = tsl::simd<{to}, "
        f"tsl::generic<{conversion.reference_lanes}>>;",
        f"  std::uint64_t rng = {differential.fuzz_seed}ULL;",
        f"  for (std::size_t iter = 0; iter < {differential.fuzz_iterations}; ++iter) {{",
        "    typename tsl::array_for<Hw>::type hin;",
        "    typename Ref::register_type rin{};",
        f"    for (std::size_t i = 0; i < {case.lanes}; ++i) "
        f"hin[i] = rin[i] = tsl::test::fuzz_next<{base}>(rng);",
        f"    typename tsl::array_for<HwTo>::type hw = "
        f"tsl::{differential.to_array_name}<HwTo>(tsl::{case.call_name}<Hw, HwTo>("
        f"tsl::{differential.from_array_name}<Hw>(hin)));",
        f"    typename RefTo::register_type ref = tsl::{case.call_name}<Ref, RefTo>(rin);",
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

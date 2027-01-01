"""Render the C++ loops that compare hardware with ``generic`` over random inputs."""

from __future__ import annotations

from tslc.support_policy import DEFAULT_SUPPORT_POLICY
from tslc.value_tests.model import ValueTestCasePlan
from tslc.value_tests.render_cpp_helpers import (
    hardware_array,
    hardware_integral_mask,
    hardware_length_guard,
    hardware_mask,
    hardware_mask_check,
    hardware_mask_result,
    hardware_register,
    hardware_result,
    plus_zero as _plus_zero,
    store_destinations,
)


def _fuzz_index_types(case: ValueTestCasePlan) -> list[str]:
    if "vidx" not in case.invocation.param_kinds:
        return []
    index, differential = case.index, case.differential
    assert index is not None and differential is not None
    return [
        f"  using HwIndex = tsl::simd<{index.base_spelling}, "
        f"tsl::{differential.hardware_extension}>;",
        f"  using RefIndex = tsl::simd<{index.base_spelling}, tsl::generic<{case.lanes}>>;",
    ]


def _differential_fuzz(case: ValueTestCasePlan) -> str:
    """A runtime PRNG loop comparing `prim<Hw>` to the generic reference `prim<Ref>` over many
    random inputs. On the first disagreement it prints the failing lane (via check_match) plus the
    reproducing iteration, seed, and the per-lane inputs, then fails."""

    differential = case.differential
    assert differential is not None
    param_kinds = case.invocation.param_kinds
    vector_positions = [
        position
        for position, kind in enumerate(param_kinds)
        if kind in {"v", DEFAULT_SUPPORT_POLICY.lane_list_kind}
    ]
    vector_index_by_position = {
        position: vector_index
        for vector_index, position in enumerate(vector_positions)
    }
    mask_positions = [
        position for position, kind in enumerate(param_kinds) if kind in {"im", "m"}
    ]
    scalar_positions = [
        position for position, kind in enumerate(param_kinds) if kind == "s"
    ]
    if any(
        kind
        not in {
            "im", "m", "ptr", "s", "sImm", "usize", "v", "vidx",
            DEFAULT_SUPPORT_POLICY.lane_list_kind,
        }
        for kind in param_kinds
    ):
        raise ValueError(
            "differential fuzz supports only mask, scalar, position, immediate, vector, "
            "and store arguments"
        )
    if differential.nonzero_argument_index is not None and len(mask_positions) > 1:
        raise ValueError("differential fuzz supports one control mask for a divisor")
    if "m" in param_kinds and differential.to_mask_name is None:
        raise ValueError("masked differential fuzz requires to_mask_name")
    lanes = case.lanes
    base = case.base_spelling

    def random_value(position: int) -> str:
        if position == differential.lane_bit_count_argument_index:
            return f"static_cast<{base}>(tsl::test::fuzz_step(rng) % (8 * sizeof({base})))"
        if differential.exact_sum_inputs:
            return f"tsl::test::fuzz_exact_summand<{base}>(rng)"
        return f"tsl::test::fuzz_lane<{base}>(rng, iter)"

    lines = [
        f"int {case.function_name}() {{",
        *hardware_length_guard(case),
        f"  using Hw = tsl::simd<{base}, tsl::{differential.hardware_extension}>;",
        f"  using Ref = tsl::simd<{base}, tsl::generic<{lanes}>>;",
        *_fuzz_index_types(case),
        f"  std::uint64_t rng = {differential.fuzz_seed}ULL;",
        f"  for (std::size_t iter = 0; iter < {differential.fuzz_iterations}; ++iter) {{",
    ]
    # Bits above the lane count must stay clear in a mask result, which only holds when they are
    # clear in its inputs. Vector results keep the noise there, to show that it is ignored.
    lane_bits = (
        f" & 0x{(1 << lanes) - 1:X}ULL"
        if case.invocation.result_kind != "v" and lanes < 64
        else ""
    )
    for mask_index, position in enumerate(mask_positions):
        bits = f"mask_bits{mask_index}"
        lines.append(
            f"    const std::uint64_t {bits} = "
            f"tsl::test::fuzz_mask(rng, iter){lane_bits};"
        )
        if param_kinds[position] == "im":
            continue
        lines.extend(
            [
                f"    typename Hw::mask_type hm{mask_index} = "
                f"{hardware_mask(case, bits)};",
                f"    typename Ref::mask_type rm{mask_index} = "
                f"tsl::{differential.to_mask_name}<Ref>("
                f"static_cast<typename Ref::imask_type>({bits}));",
            ]
        )
    if "ptr" in param_kinds:
        lines.extend(store_destinations(case, indent="    "))
    for position in scalar_positions:
        lines.append(f"    const {base} s{position} = {random_value(position)};")
    lane_positions = [
        position for position, kind in enumerate(param_kinds) if kind == "usize"
    ]
    for position in lane_positions:
        # Only a declared lane index must exist.
        bound = lanes if position == differential.lane_index_argument_index else 2 * lanes
        lines.append(
            f"    const std::size_t s{position} = "
            f"static_cast<std::size_t>(tsl::test::fuzz_step(rng) % {bound});"
        )
    for vector_index in range(len(vector_positions)):
        lines.append(f"    {hardware_array(case, lanes)} hin{vector_index};")
        lines.append(f"    typename Ref::register_type r{vector_index};")
    lines.append(f"    for (std::size_t i = 0; i < {lanes}; ++i) {{")
    for position in vector_positions:
        vector_index = vector_index_by_position[position]
        qualifier = (
            "" if position == differential.nonzero_argument_index else "const "
        )
        lines.append(
            f"      {qualifier}{base} v{vector_index} = {random_value(position)};"
        )
        if position == differential.nonzero_argument_index:
            if mask_positions:
                lines.append(
                    f"      if (((mask_bits0 >> i) & 1ULL) == 0) v{vector_index} = "
                    f"static_cast<{base}>(0);"
                )
                lines.append(
                    f"      else if (v{vector_index} == static_cast<{base}>(0)) "
                    f"v{vector_index} = static_cast<{base}>(1);"
                )
            else:
                lines.append(
                    f"      if (v{vector_index} == static_cast<{base}>(0)) "
                    f"v{vector_index} = static_cast<{base}>(1);"
                )
        lines.append(
            f"      hin{vector_index}[i] = v{vector_index}; "
            f"r{vector_index}[i] = v{vector_index};"
        )
    lines.append("    }")
    if "vidx" in param_kinds:
        assert case.index is not None and case.index.base_spelling is not None
        lines.extend(
            (
                f"    {hardware_array(case, lanes, vector='HwIndex')} hindex;",
                "    typename RefIndex::register_type rindex;",
                f"    for (std::size_t i = 0; i < {lanes}; ++i) hindex[i] = rindex[i] = "
                f"tsl::test::fuzz_lane<{case.index.base_spelling}>(rng, iter);",
            )
        )
    hw_args: list[str] = []
    ref_args: list[str] = []
    for position, kind in enumerate(param_kinds):
        if kind == "m":
            mask_index = mask_positions.index(position)
            hw_args.append(f"hm{mask_index}")
            ref_args.append(f"rm{mask_index}")
        elif kind == "im":
            bits = f"mask_bits{mask_positions.index(position)}"
            hw_args.append(f"static_cast<typename Hw::imask_type>({bits})")
            ref_args.append(f"static_cast<typename Ref::imask_type>({bits})")
        elif kind in {"s", "usize"}:
            hw_args.append(f"s{position}")
            ref_args.append(f"s{position}")
        elif kind == "vidx":
            hw_args.append(hardware_register(case, "hindex", vector="HwIndex"))
            ref_args.append("rindex")
        elif kind == "ptr":
            offset = case.memory.buffer_offset if case.memory is not None else 0
            hw_args.append(f"hw_out + {offset}")
            ref_args.append(f"ref_out + {offset}")
        elif kind == DEFAULT_SUPPORT_POLICY.lane_list_kind:
            # Buffers of equal length have the same type on all targets.
            hw_args.append(f"hin{vector_index_by_position[position]}")
            ref_args.append(f"hin{vector_index_by_position[position]}")
        elif kind != "sImm":
            vector_index = vector_index_by_position[position]
            hw_args.append(hardware_register(case, f"hin{vector_index}"))
            ref_args.append(f"r{vector_index}")
    immediate = case.invocation.immediate
    generic_values = "".join(
        f", {value}"
        for value in (
            *(() if immediate is None else (immediate,)),
            *case.invocation.axis_args,
            *case.invocation.generic_defaults,
        )
    )
    hw_index, ref_index = (
        (", HwIndex", ", RefIndex") if "vidx" in param_kinds else ("", "")
    )
    hw_call = f"tsl::{case.call_name}<Hw{hw_index}{generic_values}>({', '.join(hw_args)})"
    ref_call = f"tsl::{case.call_name}<Ref{ref_index}{generic_values}>({', '.join(ref_args)})"
    if case.invocation.result_kind == "void":
        lines.append(f"    {hw_call};")
        lines.append(f"    {ref_call};")
        check = (
            f'tsl::test::check_lanes<{base}>("{case.function_name}", '
            f"hw_out, ref_out, {2 * lanes})"
        )
    elif case.invocation.result_kind == "m":
        lines.append(f"    auto hw = {hardware_mask_result(case, hw_call)};")
        lines.append(f"    typename Ref::mask_type ref = {ref_call};")
        check = hardware_mask_check(case, case.function_name, "hw", "ref")
    elif case.invocation.result_kind == "im":
        lines.append(f"    const std::uint64_t hw = {hardware_integral_mask(case, hw_call)};")
        lines.append(f"    const auto ref = {ref_call};")
        check = f'tsl::test::check_mask_match("{case.function_name}", hw, ref, {lanes})'
    elif case.invocation.result_kind == "s":
        zero = _plus_zero(case)
        lines.append(f"    const {base} hw = {hw_call}{zero};")
        lines.append(f"    const {base} ref = {ref_call}{zero};")
        check = f'tsl::test::check_scalar<{base}>("{case.function_name}", hw, ref)'
    elif case.invocation.result_kind == "usize":
        lines.append(f"    const std::size_t hw = {hw_call};")
        lines.append(f"    const std::size_t ref = {ref_call};")
        check = f'tsl::test::check_scalar<std::size_t>("{case.function_name}", hw, ref)'
    else:
        lines.append(f"    {hardware_result(case, 'hw', hw_call, lanes)}")
        lines.append(f"    typename Ref::register_type ref = {ref_call};")
        check = f'tsl::test::check_match<{base}>("{case.function_name}", hw, ref, {lanes})'
    lines.append(f"    if ({check} != 0) {{")
    lines.append(
        f'      std::fprintf(stderr, "  reproduce: fuzz iter %zu, seed {differential.fuzz_seed}\\n", iter);'
    )
    for mask_index in range(len(mask_positions)):
        lines.append(
            f'      std::fprintf(stderr, "    mask_bits{mask_index}=%llu\\n", '
            f"static_cast<unsigned long long>(mask_bits{mask_index}));"
        )
    for position in scalar_positions:
        lines.append(f'      std::fprintf(stderr, "    arg{position}=");')
        lines.append(f"      tsl::test::print_lane<{base}>(s{position});")
        lines.append('      std::fprintf(stderr, "\\n");')
    for position in lane_positions:
        lines.append(f'      std::fprintf(stderr, "    arg{position}=%zu\\n", s{position});')
    if vector_positions:
        lines.append(f"      for (std::size_t i = 0; i < {lanes}; ++i) {{")
        lines.append('        std::fprintf(stderr, "    lane %zu:", i);')
        for position in vector_positions:
            vector_index = vector_index_by_position[position]
            lines.append(f'        std::fprintf(stderr, " arg{position}=");')
            lines.append(
                f"        tsl::test::print_lane<{base}>(hin{vector_index}[i]);"
            )
        if "vidx" in param_kinds:
            assert case.index is not None
            lines.append('        std::fprintf(stderr, " index=");')
            lines.append(
                f"        tsl::test::print_lane<{case.index.base_spelling}>(hindex[i]);"
            )
        lines.append('        std::fprintf(stderr, "\\n");')
        lines.append("      }")
    lines.append("      return 1;")
    lines.append("    }")
    lines.append("  }")
    lines.append("  return 0;")
    lines.append("}")
    return "\n".join(lines)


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


__all__ = ("_conversion_fuzz", "_differential_fuzz")

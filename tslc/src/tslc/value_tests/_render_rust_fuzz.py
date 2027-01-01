"""Render the Rust loops that compare hardware with ``Generic`` over random inputs.

They draw the same inputs in the same order as the C++ loops, so a failure repeats in both."""

from __future__ import annotations

from tslc.backend.rust_translation import rust_raw_identifier
from tslc.support_policy import DEFAULT_SUPPORT_POLICY
from tslc.value_tests._render_rust_conversion import (
    append_result_comparison,
    append_store_destinations,
)
from tslc.value_tests._render_rust_helpers import public_call, rust_extension_tag
from tslc.value_tests.model import ValueTestCasePlan

_INDENT = " " * 12


def _differential_fuzz(case: ValueTestCasePlan) -> str:
    """Compare one primitive. A failure shows the iteration, the seed, and all inputs."""

    differential = case.differential
    assert differential is not None
    kinds = case.invocation.param_kinds
    lane_list = DEFAULT_SUPPORT_POLICY.lane_list_kind
    if any(
        kind
        not in {"im", "m", "ptr", "s", "sImm", "usize", "v", "vidx", lane_list}
        for kind in kinds
    ):
        raise ValueError(
            "differential fuzz supports only mask, scalar, position, immediate, vector, "
            "and store arguments"
        )
    base, lanes = case.base_spelling, case.lanes
    vectors = [position for position, kind in enumerate(kinds) if kind in {"v", lane_list}]
    masks = [position for position, kind in enumerate(kinds) if kind in {"im", "m"}]
    if differential.nonzero_argument_index is not None and len(masks) > 1:
        raise ValueError("differential fuzz supports one control mask for a divisor")

    def random_value(position: int) -> str:
        if position == differential.lane_bit_count_argument_index:
            return f"{base}::fuzz_lane_bit_count(&mut rng)"
        if differential.exact_sum_inputs:
            return f"{base}::fuzz_exact_summand(&mut rng)"
        return f"fuzz_lane::<{base}>(&mut rng, iteration)"

    hardware = rust_extension_tag(differential.hardware_extension)
    lines = _loop_header(
        case,
        f"        type Hw = Simd<{base}, {hardware}>;",
        f"        type Ref = Simd<{base}, Generic<{lanes}>>;",
        *(
            (
                f"        type HwIndex = Simd<{case.index.base_spelling}, {hardware}>;",
                f"        type RefIndex = Simd<{case.index.base_spelling}, Generic<{lanes}>>;",
            )
            if case.index is not None
            else ()
        ),
    )
    hw_args = [""] * len(kinds)
    ref_args = [""] * len(kinds)
    shown: list[str] = []
    # Bits above the lane count must stay clear in a mask result, which only holds when they are
    # clear in its inputs. Vector results keep the noise there, to show that it is ignored.
    lane_bits = (
        f" & 0x{(1 << lanes) - 1:X}"
        if case.invocation.result_kind != "v" and lanes < 64
        else ""
    )
    for index, position in enumerate(masks):
        bits = f"mask_bits{index}"
        lines.append(f"{_INDENT}let {bits} = fuzz_mask(&mut rng, iteration){lane_bits};")
        shown.append(bits)
        for vector, args in (("Hw", hw_args), ("Ref", ref_args)):
            integral = f"{bits} as <{vector} as SimdVector>::ImaskType"
            if kinds[position] == "m":
                assert differential.to_mask_name is not None
                to_mask = rust_raw_identifier(differential.to_mask_name)
                integral = f"{to_mask}::<{vector}>({integral})"
            args[position] = integral
    if "ptr" in kinds:
        append_store_destinations(lines, case, indent=_INDENT)
        offset = case.memory.buffer_offset if case.memory is not None else 0
        position = kinds.index("ptr")
        hw_args[position] = f"hw_out.0[{offset}..].as_mut_ptr()"
        ref_args[position] = f"ref_out.0[{offset}..].as_mut_ptr()"
    for position, kind in enumerate(kinds):
        if kind == "s":
            lines.append(f"{_INDENT}let s{position}: {base} = {random_value(position)};")
            hw_args[position] = ref_args[position] = f"s{position}"
            shown.append(f"s{position}")
    for position, kind in enumerate(kinds):
        if kind == "usize":
            # Only a declared lane index must exist.
            exists = position == differential.lane_index_argument_index
            lines.append(
                f"{_INDENT}let s{position} = "
                f"(fuzz_step(&mut rng) % {lanes if exists else 2 * lanes}) as usize;"
            )
            hw_args[position] = ref_args[position] = f"s{position}"
            shown.append(f"s{position}")
    from_array = rust_raw_identifier(differential.from_array_name)
    for index, position in enumerate(vectors):
        lines.append(
            f"{_INDENT}let mut hin{index}: <Hw as SimdVector>::Array = Default::default();"
        )
        lines.append(
            f"{_INDENT}let mut r{index}: <Ref as SimdVector>::RegisterType = Default::default();"
        )
        hw_args[position] = f"{from_array}::<Hw>(&hin{index})"
        ref_args[position] = f"r{index}"
        if kinds[position] == lane_list:
            hw_args[position], ref_args[position] = f"&hin{index}", f"&r{index}"
        shown.append(_lanes(f"hin{index}", lanes))
    if vectors:
        lines.append(f"{_INDENT}for i in 0..{lanes} {{")
        for index, position in enumerate(vectors):
            value = random_value(position)
            if position == differential.nonzero_argument_index:
                value = _nonzero_divisor(base, value, masked=bool(masks))
            lines.append(f"{_INDENT}    let v{index}: {base} = {value};")
            lines.append(f"{_INDENT}    hin{index}[i] = v{index};")
            lines.append(f"{_INDENT}    r{index}[i] = v{index};")
        lines.append(f"{_INDENT}}}")
    if case.index is not None:
        position = kinds.index("vidx")
        lines.extend(
            (
                f"{_INDENT}let mut hindex: <HwIndex as SimdVector>::Array = Default::default();",
                f"{_INDENT}let mut rindex: <RefIndex as SimdVector>::RegisterType = "
                "Default::default();",
                f"{_INDENT}for i in 0..{lanes} {{",
                f"{_INDENT}    let value = "
                f"fuzz_lane::<{case.index.base_spelling}>(&mut rng, iteration);",
                f"{_INDENT}    hindex[i] = value;",
                f"{_INDENT}    rindex[i] = value;",
                f"{_INDENT}}}",
            )
        )
        hw_args[position] = f"{from_array}::<HwIndex>(&hindex)"
        ref_args[position] = "rindex"
        shown.append(_lanes("hindex", lanes))
    immediate = case.invocation.immediate
    values = "".join(
        f", {value}"
        for value in (
            *(() if immediate is None else (immediate,)),
            *case.invocation.axis_args,
            *case.invocation.generic_defaults,
            *("_" for _ in range(case.invocation.inferred_type_args)),
        )
    )
    name = rust_raw_identifier(case.call_name)
    hw_types, ref_types = (
        ("Hw", "Ref") if case.index is None else ("Hw, HwIndex", "Ref, RefIndex")
    )
    hw_call = f"{name}::<{hw_types}{values}>({', '.join(arg for arg in hw_args if arg)})"
    ref_call = f"{name}::<{ref_types}{values}>({', '.join(arg for arg in ref_args if arg)})"
    append_result_comparison(
        lines,
        case,
        public_call(case, hw_call),
        public_call(case, ref_call),
        indent=_INDENT,
        inputs=_inputs(case, shown),
    )
    lines.extend(("        }", "    }"))
    return "\n".join(lines)


def _conversion_fuzz(case: ValueTestCasePlan) -> str:
    """Compare one numeric conversion in the lanes that both results have."""

    differential = case.differential
    target = case.target
    assert differential is not None and differential.conversion is not None
    assert target is not None and target.base_spelling is not None
    conversion = differential.conversion
    base, to = case.base_spelling, target.base_spelling
    hardware = rust_extension_tag(differential.hardware_extension)
    result = hardware if conversion.hardware_target else f"Generic<{target.lanes}>"
    lines = _loop_header(
        case,
        f"        type Hw = Simd<{base}, {hardware}>;",
        f"        type HwTo = Simd<{to}, {result}>;",
        f"        type Ref = Simd<{base}, Generic<{conversion.reference_lanes}>>;",
        f"        type RefTo = Simd<{to}, Generic<{conversion.reference_target_lanes}>>;",
    )
    name = rust_raw_identifier(case.call_name)
    from_array = rust_raw_identifier(differential.from_array_name)
    loads = case.invocation.param_kinds == ("cptr+",)
    chunk = case.invocation.immediate
    index = "" if chunk is None else f", {chunk}"
    operand = "memory.as_ptr()" if loads else f"{from_array}::<Hw>(&hin)"
    reference_operand = "memory.as_ptr()" if loads else "rin"
    call = public_call(case, f"{name}::<Hw, HwTo{index}>({operand})")
    reference = public_call(case, f"{name}::<Ref, RefTo{index}>({reference_operand})")
    if conversion.hardware_target:
        assert differential.to_array_name is not None
        call = f"{rust_raw_identifier(differential.to_array_name)}::<HwTo>({call})"
    compared = (
        f"if in_integer_range::<{to}>(hin[i]) {{ " if conversion.in_range_only else ""
    )
    buffers = (
        (f"{_INDENT}let mut memory = [0 as {base}; {case.lanes}];",)
        if loads
        else (
            f"{_INDENT}let mut hin: <Hw as SimdVector>::Array = Default::default();",
            f"{_INDENT}let mut rin: <Ref as SimdVector>::RegisterType = Default::default();",
        )
    )
    stores = (
        (f"{_INDENT}    memory[i] = value;",)
        if loads
        else (f"{_INDENT}    hin[i] = value;", f"{_INDENT}    rin[i] = value;")
    )
    lines.extend(
        (
            *buffers,
            f"{_INDENT}for i in 0..{case.lanes} {{",
            f"{_INDENT}    let value = fuzz_lane::<{base}>(&mut rng, iteration);",
            *stores,
            f"{_INDENT}}}",
            f"{_INDENT}let hw = {call};",
            f"{_INDENT}let reference = {reference};",
            f"{_INDENT}for i in 0..{conversion.compared_lanes} {{ {compared}"
            "assert!(hw[i].lane_eq(reference[i]), "
            f'"{case.function_name} lane {{}}: expected {{:?}}, got {{:?}}; {{}}", '
            f"i, reference[i], hw[i], {_inputs(case, [_lanes('memory' if loads else 'hin', case.lanes)])}); "
            f"{'} ' if compared else ''}}}",
            "        }",
            "    }",
        )
    )
    return "\n".join(lines)


def _loop_header(case: ValueTestCasePlan, *types: str) -> list[str]:
    differential = case.differential
    assert differential is not None
    return [
        "    #[test]",
        f"    fn {case.function_name}() {{",
        *types,
        f"        let mut rng: u64 = {differential.fuzz_seed};",
        f"        for iteration in 0..{differential.fuzz_iterations} {{",
    ]


def _nonzero_divisor(base: str, value: str, *, masked: bool) -> str:
    """Inactive lanes divide by zero, which a masked division must not do."""

    nonzero = f"match {value} {{ v if v == (0 as {base}) => 1 as {base}, v => v }}"
    if not masked:
        return nonzero
    return f"{{ let v = {nonzero}; if mask_bit(mask_bits0, i) {{ v }} else {{ 0 as {base} }} }}"


def _lanes(buffer: str, lanes: int) -> str:
    return f"(0..{lanes}).map(|i| {buffer}[i]).collect::<Vec<_>>()"


def _inputs(case: ValueTestCasePlan, values: list[str]) -> str:
    assert case.differential is not None
    shown = " ".join("{:?}" for _ in values)
    return (
        f'format!("iteration {{}}, seed {case.differential.fuzz_seed}, inputs {shown}", '
        f"iteration, {', '.join(values)})"
    )


__all__ = ("_conversion_fuzz", "_differential_fuzz")

"""Render Rust memory-oriented value-test cases."""

from __future__ import annotations

from tslc.backend.rust_translation import rust_raw_identifier
from tslc.value_tests._render_rust_helpers import (
    axis_args,
    rust_extension_tag,
    rust_string_literal,
)
from tslc.value_tests.literals import rust_literal, rust_literal_list, token_truthy
from tslc.value_tests.model import ValueTestCasePlan, ValueTestMemory


def _memory(case: ValueTestCasePlan) -> ValueTestMemory:
    return case.memory if case.memory is not None else ValueTestMemory()


def _buffer_length(case: ValueTestCasePlan) -> int:
    """The plan registry makes MEMORY_LENGTH mandatory for callers of this."""

    memory = case.memory
    assert memory is not None and memory.buffer_length is not None
    return memory.buffer_length


def _vector_type(case: ValueTestCasePlan, base: str, lanes: int) -> str:
    """A memory case runs on ``Generic`` or, with a differential plan, on hardware."""

    if case.differential is None:
        return f"Simd<{base}, Generic<{lanes}>>"
    return f"Simd<{base}, {rust_extension_tag(case.differential.hardware_extension)}>"


def _register(
    case: ValueTestCasePlan, vector: str, name: str, source: str, lanes: int
) -> list[str]:
    differential = case.differential
    if differential is None:
        return [
            f"        let mut {name}: <{vector} as SimdVector>::RegisterType = "
            "Default::default();",
            f"        for i in 0..{lanes} {{ {name}[i] = {source}[i]; }}",
        ]
    return [
        f"        let mut {name}_lanes: <{vector} as SimdVector>::Array = Default::default();",
        f"        for i in 0..{lanes} {{ {name}_lanes[i] = {source}[i]; }}",
        f"        let {name} = {rust_raw_identifier(differential.from_array_name)}"
        f"::<{vector}>(&{name}_lanes);",
    ]


def _control_mask(case: ValueTestCasePlan) -> str:
    bits = f"{case.inputs.masks[0]}u64"
    differential = case.differential
    if differential is not None:
        assert differential.to_mask_name is not None
        bits = (
            f"{rust_raw_identifier(differential.to_mask_name)}::<Vec>("
            f"{bits} as <Vec as SimdVector>::ImaskType)"
        )
    return f"        let mask: <Vec as SimdVector>::MaskType = {bits};"


def _vector_result(case: ValueTestCasePlan, call: str) -> str:
    differential = case.differential
    if differential is None:
        return f"        let result = {call};"
    assert differential.to_array_name is not None
    return (
        f"        let result = {rust_raw_identifier(differential.to_array_name)}"
        f"::<Vec>({call});"
    )


def _zeroed_memory(case: ValueTestCasePlan, storage_type: str, length: int) -> list[str]:
    """Declare ``buf``. Native aligned access needs the alignment of the widest register."""

    array = f"[{storage_type}; {length}]"
    zeros = f"[Default::default(); {length}]"
    if case.differential is None:
        return [f"        let mut buf: {array} = {zeros};"]
    return [
        "        #[repr(C, align(64))]",
        f"        struct Memory({array});",
        f"        let mut memory = Memory({zeros});",
        "        let buf = &mut memory.0;",
    ]


def _load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    axis = axis_args(case)
    buflen = memory.buffer_offset + case.lanes
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        type Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
            f"        let in0: [{case.base_spelling}; {case.lanes}] = [{literals}];",
            *_zeroed_memory(case, case.base_spelling, buflen),
            f"        for i in 0..{case.lanes} {{ buf[{memory.buffer_offset} + i] = in0[i]; }}",
            f"        let expected: [{case.base_spelling}; {case.lanes}] = [{expected}];",
            _vector_result(
                case,
                f"unsafe {{ {rust_raw_identifier(case.call_name)}"
                f"::<Vec{axis}>(buf.as_ptr().add({memory.buffer_offset})) }}",
            ),
            f"        for i in 0..{case.lanes} {{ assert!(result[i].lane_eq(expected[i]), "
            f'"{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], result[i]); }",
            "    }",
        ]
    )


def _store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    axis = axis_args(case)
    buflen = _buffer_length(case)
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        type Vec = Simd<{case.base_spelling}, Generic<{case.lanes}>>;",
            f"        let in0: [{case.base_spelling}; {case.lanes}] = [{literals}];",
            "        let mut v0: <Vec as SimdVector>::RegisterType = Default::default();",
            f"        for i in 0..{case.lanes} {{ v0[i] = in0[i]; }}",
            f"        let mut buf: [{case.base_spelling}; {buflen}] = "
            f"[Default::default(); {buflen}];",
            f"        unsafe {{ {rust_raw_identifier(case.call_name)}::<Vec{axis}, _>(",
            f"            buf.as_mut_ptr().add({memory.buffer_offset}),",
            "            v0,",
            "        ); }",
            f"        let expected: [{case.base_spelling}; {buflen}] = [{expected}];",
            f"        for i in 0..{buflen} {{ assert!(buf[i].lane_eq(expected[i]), "
            f'"{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], buf[i]); }",
            "    }",
        ]
    )


def _scalar_pointer_load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = rust_literal(case.expectation.values[0], case.type_tag)
    axis = axis_args(case)
    buflen = _buffer_length(case)
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        type Vec = Simd<{case.base_spelling}, Generic<{case.lanes}>>;",
            f"        let in0: [{case.base_spelling}; {buflen}] = [{literals}];",
            f"        let mut buf: [{case.base_spelling}; {buflen}] = "
            f"[Default::default(); {buflen}];",
            f"        for i in 0..{buflen} {{ buf[i] = in0[i]; }}",
            f"        let result = unsafe {{ {rust_raw_identifier(case.call_name)}"
            f"::<Vec{axis}>(buf.as_ptr().add({memory.buffer_offset})) }};",
            f"        let expected: {case.base_spelling} = {expected};",
            f"        assert!(result.lane_eq(expected), "
            f'"{case.case_name}: expected {{:?}}, got {{:?}}", expected, result);',
            "    }",
        ]
    )


def _scalar_pointer_store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    value = rust_literal(case.inputs.scalars[0], case.type_tag)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    buflen = _buffer_length(case)
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        type Vec = Simd<{case.base_spelling}, Generic<{case.lanes}>>;",
            f"        let value: {case.base_spelling} = {value};",
            f"        let mut buf: [{case.base_spelling}; {buflen}] = "
            f"[Default::default(); {buflen}];",
            f"        unsafe {{ {rust_raw_identifier(case.call_name)}::<Vec{axis_args(case)}, _>(",
            f"            buf.as_mut_ptr().add({memory.buffer_offset}),",
            "            value,",
            "        ); }",
            f"        let expected: [{case.base_spelling}; {buflen}] = [{expected}];",
            f"        for i in 0..{buflen} {{ assert!(buf[i].lane_eq(expected[i]), "
            f'"{case.case_name} element {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], buf[i]); }",
            "    }",
        ]
    )


def _mask_storage(case: ValueTestCasePlan) -> tuple[str, str]:
    """The element type of the buffer that holds a mask, and its type tag."""

    if _memory(case).storage == "lane_bits":
        return "u8", "ui8"
    target = case.target
    assert target is not None
    assert target.type_tag is not None and target.base_spelling is not None
    return target.base_spelling, target.type_tag


def _mask_pointer_load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    storage_type, input_type = _mask_storage(case)
    literals = rust_literal_list(case.inputs.vectors[0], input_type)
    expected = int(case.expectation.values[0])
    axis = axis_args(case)
    buflen = _buffer_length(case)
    lines = [
        "    #[test]",
        f"    fn {case.function_name}() {{",
        f"        type Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
        f"        let in0: [{storage_type}; {buflen}] = [{literals}];",
        *_zeroed_memory(case, storage_type, buflen),
        f"        for i in 0..{buflen} {{ buf[i] = in0[i]; }}",
        f"        let result = unsafe {{ {rust_raw_identifier(case.call_name)}::<Vec{axis}>(",
        f"            buf.as_ptr().add({memory.buffer_offset})"
        + ("" if memory.storage == "lane_bits" else " as *const <Vec as SimdVector>::BaseType"),
        "        ) };",
    ]
    if case.differential is not None:
        assert case.differential.to_integral_name is not None
        lines.extend(
            [
                f"        let result = "
                f"{rust_raw_identifier(case.differential.to_integral_name)}::<Vec>(result);",
                f"        assert!(!mask_has_excess_bits(result as u64, {case.lanes}), "
                f'"{case.case_name}: mask {{:#x}} sets bits above the lane count", '
                "result as u64);",
            ]
        )
    lines.extend(
        [
            f"        for i in 0..{case.lanes} {{ assert_eq!("
            f"mask_bit(result as u64, i), mask_bit({expected}u64, i), "
            f'"{case.case_name} lane {{}}", i); }}',
            "    }",
        ]
    )
    return "\n".join(lines)


def _mask_store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    storage_type, expected_type = _mask_storage(case)
    expected = rust_literal_list(case.expectation.values, expected_type)
    axis = axis_args(case)
    buflen = _buffer_length(case)
    lines = [
        "    #[test]",
        f"    fn {case.function_name}() {{",
        f"        type Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
        _control_mask(case),
        *_zeroed_memory(case, storage_type, buflen),
        f"        let expected: [{storage_type}; {buflen}] = [{expected}];",
        f"        unsafe {{ {rust_raw_identifier(case.call_name)}::<Vec{axis}>(",
        f"            buf.as_mut_ptr().add({memory.buffer_offset})"
        + ("," if memory.storage == "lane_bits" else " as *mut <Vec as SimdVector>::BaseType,"),
        "            mask,",
        "        ); }",
        f"        for i in 0..{buflen} {{ assert!(buf[i].lane_eq(expected[i]), ",
        f'            "{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", ',
        "            i, expected[i], buf[i]); }",
        "    }",
    ]
    return "\n".join(lines)


def _masked_pointer_load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    axis = axis_args(case)
    buflen = memory.buffer_offset + case.lanes
    pointer = (
        "buf.as_ptr()"
        if memory.buffer_offset == 0
        else f"buf.as_ptr().add({memory.buffer_offset})"
    )
    lines = [
        "    #[test]",
        f"    fn {case.function_name}() {{",
        f"        type Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
        _control_mask(case),
        f"        let in0: [{case.base_spelling}; {case.lanes}] = [{literals}];",
        *_zeroed_memory(case, case.base_spelling, buflen),
        f"        for i in 0..{case.lanes} {{ buf[{memory.buffer_offset} + i] = in0[i]; }}",
    ]
    call_args = f"mask, {pointer}"
    if len(case.inputs.vectors) == 2:
        pass_through = rust_literal_list(case.inputs.vectors[1], case.type_tag)
        lines.extend(
            [
                f"        let in1: [{case.base_spelling}; {case.lanes}] = [{pass_through}];",
                *_register(case, "Vec", "v1", "in1", case.lanes),
            ]
        )
        call_args += ", v1"
    lines.extend(
        [
            f"        let expected: [{case.base_spelling}; {case.lanes}] = [{expected}];",
            _vector_result(
                case,
                f"unsafe {{ {rust_raw_identifier(case.call_name)}"
                f"::<Vec{axis}>({call_args}) }}",
            ),
            f"        for i in 0..{case.lanes} {{ assert!(result[i].lane_eq(expected[i]), "
            f'"{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], result[i]); }",
            "    }",
        ]
    )
    return "\n".join(lines)


def _masked_pointer_store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    axis = axis_args(case)
    buflen = _buffer_length(case)
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        type Vec = Simd<{case.base_spelling}, Generic<{case.lanes}>>;",
            f"        let mask: <Vec as SimdVector>::MaskType = {case.inputs.masks[0]}u64;",
            f"        let in0: [{case.base_spelling}; {case.lanes}] = [{literals}];",
            "        let mut v0: <Vec as SimdVector>::RegisterType = Default::default();",
            f"        for i in 0..{case.lanes} {{ v0[i] = in0[i]; }}",
            f"        let mut buf: [{case.base_spelling}; {buflen}] = "
            f"[Default::default(); {buflen}];",
            f"        unsafe {{ {rust_raw_identifier(case.call_name)}::<Vec{axis}>(",
            "            mask,",
            f"            buf.as_mut_ptr().add({memory.buffer_offset}),",
            "            v0,",
            "        ); }",
            f"        let expected: [{case.base_spelling}; {buflen}] = [{expected}];",
            f"        for i in 0..{buflen} {{ assert!(buf[i].lane_eq(expected[i]), "
            f'"{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], buf[i]); }",
            "    }",
        ]
    )


def _memory_copy(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    src = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    src_len = len(case.inputs.vectors[0])
    dst_len = _buffer_length(case)
    count = rust_literal(case.inputs.scalars[0], case.type_tag)
    zero = rust_literal("0", case.type_tag)
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        type Vec = Simd<{case.base_spelling}, Generic<{case.lanes}>>;",
            f"        let src_in: [{case.base_spelling}; {src_len}] = [{src}];",
            f"        let mut src: [{case.base_spelling}; {src_len + memory.source_offset}] = "
            f"[Default::default(); {src_len + memory.source_offset}];",
            f"        let mut dst: [{case.base_spelling}; {dst_len}] = "
            f"[Default::default(); {dst_len}];",
            f"        for i in 0..{src_len} {{ src[{memory.source_offset} + i] = src_in[i]; }}",
            f"        unsafe {{ {rust_raw_identifier(case.call_name)}::<Vec>(",
            f"            dst.as_mut_ptr().add({memory.buffer_offset}),",
            f"            src.as_ptr().add({memory.source_offset}),",
            f"            {count},",
            f"            {zero},",
            "        ); }",
            f"        let expected: [{case.base_spelling}; {dst_len}] = [{expected}];",
            f"        for i in 0..{dst_len} {{ assert!(dst[i].lane_eq(expected[i]), "
            f'"{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], dst[i]); }",
            "    }",
        ]
    )


def _pointer_lifetime(case: ValueTestCasePlan) -> str:
    args = ", ".join(f"{value}usize" for value in case.inputs.scalars)
    alignment = case.inputs.scalars[1] if len(case.inputs.scalars) > 1 else None
    expect_nonnull = token_truthy(case.expectation.values[0])
    lines = [
        "    #[test]",
        f"    fn {case.function_name}() {{",
        f"        let ptr = {rust_raw_identifier(case.call_name)}({args});",
    ]
    if expect_nonnull:
        lines.append(f'        assert!(!ptr.is_null(), "{case.case_name}: null pointer");')
    else:
        lines.append(
            f'        assert!(ptr.is_null(), "{case.case_name}: expected null pointer");'
        )
    if alignment is not None and expect_nonnull:
        lines.append(
            f"        assert_eq!((ptr as usize) % {alignment}usize, 0, "
            f'"{case.case_name}: pointer alignment");'
        )
    lines.append("        if !ptr.is_null() { unsafe { mem_free(ptr); } }")
    lines.append("    }")
    return "\n".join(lines)


def _pointer_free(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    count = case.inputs.scalars[0]
    if memory.alignment is None:
        alloc = f"mem_alloc({count}usize)"
    else:
        alloc = f"mem_alloc_aligned({memory.alignment}usize, {count}usize)"
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        let ptr = unsafe {{ {alloc} }};",
            f'        assert!(!ptr.is_null(), "{case.case_name}: setup allocation failed");',
            f"        unsafe {{ {rust_raw_identifier(case.call_name)}(ptr); }}",
            "    }",
        ]
    )


def _indexed_load(case: ValueTestCasePlan) -> str:
    index = case.index
    target = case.target
    assert target is not None and target.lanes is not None
    assert index is not None and index.lanes is not None and index.style is not None
    assert case.invocation.immediate is not None
    data = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    index_type = index.type_tag if index.type_tag is not None else case.type_tag
    index_base = (
        index.base_spelling if index.base_spelling is not None else case.base_spelling
    )
    indices = rust_literal_list(case.inputs.vectors[1], index_type)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    lanes = target.lanes
    index_lanes = index.lanes
    scale = case.invocation.immediate
    pointer_indices = index.style == "pointer"
    lines = [
        "    #[test]",
        f"    fn {case.function_name}() {{",
        f"        type Vec = {_vector_type(case, case.base_spelling, lanes)};",
        f"        type Indices = {_vector_type(case, index_base, index_lanes)};",
        f"        let data_in: [{case.base_spelling}; {len(case.inputs.vectors[0])}] = [{data}];",
        f"        let idx_in: [{index_base}; {index_lanes}] = [{indices}];",
        f"        let mut data: [{case.base_spelling}; {len(case.inputs.vectors[0])}] = "
        f"[Default::default(); {len(case.inputs.vectors[0])}];",
        f"        for i in 0..{len(case.inputs.vectors[0])} {{ data[i] = data_in[i]; }}",
    ]
    if not pointer_indices:
        lines.extend(_register(case, "Indices", "idx", "idx_in", index_lanes))
    if case.inputs.masks:
        source = rust_literal_list(case.inputs.vectors[2], case.type_tag)
        lines.append(_control_mask(case))
        lines.append(f"        let source_in: [{case.base_spelling}; {lanes}] = [{source}];")
        lines.extend(_register(case, "Vec", "source", "source_in", lanes))
        args = "mask, data.as_ptr(), idx, source"
    elif pointer_indices:
        args = "data.as_ptr(), idx_in.as_ptr()"
    else:
        args = "data.as_ptr(), idx"
    lines.extend(
        [
            _vector_result(
                case,
                f"unsafe {{ {rust_raw_identifier(case.call_name)}"
                f"::<Vec, Indices, {scale}, {index_lanes}>({args}) }}",
            ),
            f"        let expected: [{case.base_spelling}; {lanes}] = [{expected}];",
            f"        for i in 0..{lanes} {{ assert!(result[i].lane_eq(expected[i]), "
            f'"{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], result[i]); }",
            "    }",
        ]
    )
    return "\n".join(lines)


def _indexed_store(case: ValueTestCasePlan) -> str:
    index = case.index
    assert index is not None and index.lanes is not None
    assert case.invocation.immediate is not None
    values = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    index_type = index.type_tag if index.type_tag is not None else case.type_tag
    index_base = (
        index.base_spelling if index.base_spelling is not None else case.base_spelling
    )
    indices = rust_literal_list(case.inputs.vectors[1], index_type)
    expected = rust_literal_list(case.expectation.values, case.type_tag)
    lanes = case.lanes
    index_lanes = index.lanes
    scale = case.invocation.immediate
    buflen = _buffer_length(case)
    lines = [
        "    #[test]",
        f"    fn {case.function_name}() {{",
        f"        type Vec = {_vector_type(case, case.base_spelling, lanes)};",
        f"        type Indices = {_vector_type(case, index_base, index_lanes)};",
        f"        let value_in: [{case.base_spelling}; {lanes}] = [{values}];",
        f"        let idx_in: [{index_base}; {index_lanes}] = [{indices}];",
        f"        let mut data: [{case.base_spelling}; {buflen}] = [Default::default(); {buflen}];",
        *_register(case, "Vec", "values", "value_in", lanes),
        *_register(case, "Indices", "idx", "idx_in", index_lanes),
    ]
    if case.inputs.masks:
        lines.append(_control_mask(case))
        lines.append(
            f"        unsafe {{ {rust_raw_identifier(case.call_name)}"
            f"::<Vec, Indices, {scale}, {index_lanes}>(mask, data.as_mut_ptr(), idx, values); }}"
        )
    else:
        lines.append(
            f"        unsafe {{ {rust_raw_identifier(case.call_name)}"
            f"::<Vec, Indices, {scale}, {index_lanes}>(data.as_mut_ptr(), idx, values); }}"
        )
    lines.extend(
        [
            f"        let expected: [{case.base_spelling}; {buflen}] = [{expected}];",
            f"        for i in 0..{buflen} {{ assert!(data[i].lane_eq(expected[i]), "
            f'"{case.case_name} lane {{}}: expected {{:?}}, got {{:?}}", '
            "i, expected[i], data[i]); }",
            "    }",
        ]
    )
    return "\n".join(lines)


def _stream(case: ValueTestCasePlan) -> str:
    literals = rust_literal_list(case.inputs.vectors[0], case.type_tag)
    modifier = rust_literal(case.inputs.scalars[0], case.type_tag)
    assert case.expectation.text is not None
    expected = rust_string_literal(case.expectation.text)
    return "\n".join(
        [
            "    #[test]",
            f"    fn {case.function_name}() {{",
            f"        type Vec = Simd<{case.base_spelling}, Generic<{case.lanes}>>;",
            f"        let in0: [{case.base_spelling}; {case.lanes}] = [{literals}];",
            "        let mut v0: <Vec as SimdVector>::RegisterType = Default::default();",
            f"        for i in 0..{case.lanes} {{ v0[i] = in0[i]; }}",
            "        let mut out = String::new();",
            f"        let result = {rust_raw_identifier(case.call_name)}::<Vec>(",
            f"            &mut out, v0, {modifier},",
            "        );",
            f"        assert_eq!(result.as_str(), {expected}, \"{case.case_name}\");",
            "    }",
        ]
    )


__all__ = (
    "_indexed_load",
    "_indexed_store",
    "_load",
    "_mask_pointer_load",
    "_mask_store",
    "_masked_pointer_load",
    "_masked_pointer_store",
    "_memory_copy",
    "_pointer_free",
    "_pointer_lifetime",
    "_scalar_pointer_load",
    "_scalar_pointer_store",
    "_store",
    "_stream",
)

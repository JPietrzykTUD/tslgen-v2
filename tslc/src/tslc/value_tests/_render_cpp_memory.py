"""Render memory-oriented C++ value-test cases."""

from __future__ import annotations

from tslc.catalog.preconditions import PreconditionErrorKind
from tslc.value_tests.case_components import ValueTestInvalidPreconditionValue
from tslc.value_tests.lane_math import runtime_tile_index as _runtime_tile_index
from tslc.value_tests.literals import cpp_literal, cpp_literal_list, token_truthy
from tslc.value_tests.model import ValueTestCasePlan, ValueTestMemory
from tslc.value_tests.render_cpp_helpers import (
    append_runtime_vector_input as _append_runtime_vector_input,
    axis_suffix as _axis_suffix,
    cpp_string_literal as _cpp_string_literal,
    hardware_array as _hardware_array,
    hardware_length_guard as _hardware_length_guard,
    hardware_mask as _hardware_mask,
    hardware_mask_check as _hardware_mask_check,
    hardware_mask_result as _hardware_mask_result,
    hardware_register as _hardware_register,
    hardware_result as _hardware_result,
    scalable_header as _scalable_header,
    scalable_mask_check as _scalable_mask_check,
    scalable_mask_from_bits as _scalable_mask_from_bits,
    uint_literal as _uint_literal,
)

# Both C++ forms of the bits of `mask`, as `check_lane_bits` takes them.
_LANE_BITS_OF_MASK = (
    "tsl::lane_bits<Vec>(mask), "
    "[&](auto check) { return tsl::with_lane_bits<Vec>(mask, check); }"
)


def _memory(case: ValueTestCasePlan) -> ValueTestMemory:
    return case.memory if case.memory is not None else ValueTestMemory()


def _buffer_length(case: ValueTestCasePlan) -> int:
    """The plan registry makes MEMORY_LENGTH mandatory for callers of this."""

    memory = case.memory
    assert memory is not None and memory.buffer_length is not None
    return memory.buffer_length


def _vector_type(case: ValueTestCasePlan, base: str, lanes: int) -> str:
    """A memory case runs on ``generic`` or, with a differential plan, on hardware."""

    if case.differential is None:
        return f"tsl::simd<{base}, tsl::generic<{lanes}>>"
    return f"tsl::simd<{base}, tsl::{case.differential.hardware_extension}>"


def _register(
    case: ValueTestCasePlan, vector: str, name: str, source: str, lanes: int
) -> list[str]:
    if case.differential is None:
        return [
            f"  typename {vector}::register_type {name};",
            f"  for (std::size_t i = 0; i < {lanes}; ++i) {name}[i] = {source}[i];",
        ]
    return [
        f"  {_hardware_array(case, lanes, vector=vector)} {name}_lanes;",
        f"  for (std::size_t i = 0; i < {lanes}; ++i) {name}_lanes[i] = {source}[i];",
        f"  typename {vector}::register_type {name} = "
        f"{_hardware_register(case, f'{name}_lanes', vector=vector)};",
    ]


def _control_mask(case: ValueTestCasePlan) -> str:
    bits = _uint_literal(case.inputs.masks[0])
    mask = bits if case.differential is None else _hardware_mask(case, bits, vector="Vec")
    return f"  typename Vec::mask_type mask = {mask};"


def _vector_result(case: ValueTestCasePlan, call: str) -> str:
    if case.differential is None:
        return f"  typename Vec::register_type result = {call};"
    return f"  {_hardware_result(case, 'result', call, case.lanes, vector='Vec')}"


def _memory_alignment(case: ValueTestCasePlan) -> str:
    """Native aligned access needs the alignment of the widest register."""

    return "" if case.differential is None else "alignas(64) "


def _scalar_pointer_load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = cpp_literal(case.expectation.values[0], case.type_tag)
    axis = _axis_suffix(case)
    buflen = _buffer_length(case)
    lines = [
        f"int {case.function_name}() {{",
        f"  using Vec = tsl::simd<{case.base_spelling}, tsl::generic<{case.lanes}>>;",
        f"  static const {case.base_spelling} in0[{buflen}] = {{{literals}}};",
        f"  {case.base_spelling} buf[{buflen}] = {{0}};",
        f"  for (std::size_t i = 0; i < {buflen}; ++i) buf[i] = in0[i];",
        f"  {case.base_spelling} result = tsl::{case.call_name}<Vec{axis}>(buf + {memory.buffer_offset});",
        f"  {case.base_spelling} expected = {expected};",
        f'  return tsl::test::check_scalar<{case.base_spelling}>("{case.case_name}", result, expected);',
        "}",
    ]
    return "\n".join(lines)

def _scalar_pointer_store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    value = cpp_literal(case.inputs.scalars[0], case.type_tag)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    buflen = _buffer_length(case)
    lines = [
        f"int {case.function_name}() {{",
        f"  using Vec = tsl::simd<{case.base_spelling}, tsl::generic<{case.lanes}>>;",
        f"  const {case.base_spelling} value = {value};",
        f"  {case.base_spelling} buf[{buflen}] = {{0}};",
        f"  tsl::{case.call_name}<Vec{_axis_suffix(case)}>(buf + {memory.buffer_offset}, value);",
        f"  static const {case.base_spelling} expected[{buflen}] = {{{expected}}};",
        f'  return tsl::test::check_lanes<{case.base_spelling}>('
        f'"{case.case_name}", buf, expected, {buflen});',
        "}",
    ]
    return "\n".join(lines)

def _mask_storage(case: ValueTestCasePlan) -> tuple[str, str]:
    """The element type of the buffer that holds a mask, and its type tag."""

    if _memory(case).storage == "lane_bits":
        return "std::uint8_t", "ui8"
    target = case.target
    assert target is not None
    assert target.type_tag is not None and target.base_spelling is not None
    return target.base_spelling, target.type_tag


def _mask_pointer(case: ValueTestCasePlan, pointer_type: str) -> str:
    memory = _memory(case)
    pointer = f"buf + {memory.buffer_offset}"
    if memory.storage == "lane_bits":
        return pointer
    return f"reinterpret_cast<{pointer_type}>({pointer})"


def _mask_pointer_load(case: ValueTestCasePlan) -> str:
    expected_bits = int(case.expectation.values[0])
    storage_type, storage_tag = _mask_storage(case)
    literals = cpp_literal_list(case.inputs.vectors[0], storage_tag)
    axis = _axis_suffix(case)
    buflen = _buffer_length(case)
    call = (
        f"tsl::{case.call_name}<Vec{axis}>("
        f"{_mask_pointer(case, 'typename Vec::base_type const *')})"
    )
    lines = [
        f"int {case.function_name}() {{",
        *_hardware_length_guard(case),
        f"  using Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
        f"  static const {storage_type} in0[{buflen}] = {{{literals}}};",
        f"  {_memory_alignment(case)}{storage_type} buf[{buflen}] = {{0}};",
        f"  for (std::size_t i = 0; i < {buflen}; ++i) buf[i] = in0[i];",
    ]
    if case.differential is not None:
        lines.extend(
            [
                f"  auto result = {_hardware_mask_result(case, call, vector='Vec')};",
                "  return "
                + _hardware_mask_check(
                    case,
                    case.case_name,
                    "result",
                    _uint_literal(str(expected_bits)),
                    vector="Vec",
                )
                + ";",
                "}",
            ]
        )
        return "\n".join(lines)
    bits = ", ".join("1" if (expected_bits >> i) & 1 else "0" for i in range(case.lanes))
    lines.extend(
        [
            f"  typename Vec::mask_type result = {call};",
            f"  static const int expected[{case.lanes}] = {{{bits}}};",
            f'  return tsl::test::check_mask("{case.case_name}", result, expected, {case.lanes});',
            "}",
        ]
    )
    return "\n".join(lines)

def _mask_store(case: ValueTestCasePlan) -> str:
    buffer_type, storage_tag = _mask_storage(case)
    expected = cpp_literal_list(case.expectation.values, storage_tag)
    axis = _axis_suffix(case)
    buflen = _buffer_length(case)
    lines = [
        f"int {case.function_name}() {{",
        *_hardware_length_guard(case),
        f"  using Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
        _control_mask(case),
        f"  {_memory_alignment(case)}{buffer_type} buf[{buflen}] = {{0}};",
        f"  static const {buffer_type} expected[{buflen}] = {{{expected}}};",
        f"  tsl::{case.call_name}<Vec{axis}>("
        f"{_mask_pointer(case, 'typename Vec::base_type *')}, mask);",
        f"  int failures = tsl::test::check_lanes<{buffer_type}>("
        f'"{case.case_name}", buf, expected, {buflen});',
    ]
    if _memory(case).storage == "lane_bits":
        lines.append(
            f'  failures += tsl::test::check_lane_bits("{case.case_name}", '
            f"{_LANE_BITS_OF_MASK}, {_mask_pointer(case, '')}, {case.lanes});"
        )
    lines.extend(["  return failures;", "}"])
    return "\n".join(lines)

def _masked_pointer_load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    axis = _axis_suffix(case)
    lines = [
        f"int {case.function_name}() {{",
        *_hardware_length_guard(case),
        f"  using Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
        _control_mask(case),
        f"  static const {case.base_spelling} in0[{case.lanes}] = {{{literals}}};",
        f"  {_memory_alignment(case)}{case.base_spelling} "
        f"buf[{memory.buffer_offset + case.lanes}] = {{0}};",
        f"  for (std::size_t i = 0; i < {case.lanes}; ++i) "
        f"buf[{memory.buffer_offset} + i] = in0[i];",
    ]
    call_args = f"mask, buf + {memory.buffer_offset}"
    if len(case.inputs.vectors) == 2:
        pass_through = cpp_literal_list(case.inputs.vectors[1], case.type_tag)
        lines.extend(
            [
                f"  static const {case.base_spelling} in1[{case.lanes}] = {{{pass_through}}};",
                *_register(case, "Vec", "v1", "in1", case.lanes),
            ]
        )
        call_args += ", v1"
    lines.extend(
        [
            _vector_result(case, f"tsl::{case.call_name}<Vec{axis}>({call_args})"),
            f"  static const {case.base_spelling} expected[{case.lanes}] = {{{expected}}};",
            f'  return tsl::test::check_lanes<{case.base_spelling}>('
            f'"{case.case_name}", result, expected, {case.lanes});',
            "}",
        ]
    )
    return "\n".join(lines)

def _masked_pointer_store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    axis = _axis_suffix(case)
    buflen = _buffer_length(case)
    lines = [
        f"int {case.function_name}() {{",
        f"  using Vec = tsl::simd<{case.base_spelling}, tsl::generic<{case.lanes}>>;",
        f"  typename Vec::mask_type mask = {_uint_literal(case.inputs.masks[0])};",
        f"  static const {case.base_spelling} in0[{case.lanes}] = {{{literals}}};",
        "  typename Vec::register_type v;",
        f"  for (std::size_t i = 0; i < {case.lanes}; ++i) v[i] = in0[i];",
        f"  {case.base_spelling} buf[{buflen}] = {{0}};",
        f"  tsl::{case.call_name}<Vec{axis}>(mask, buf, v);",
        f"  static const {case.base_spelling} expected[{buflen}] = {{{expected}}};",
        f'  return tsl::test::check_lanes<{case.base_spelling}>('
        f'"{case.case_name}", buf, expected, {buflen});',
        "}",
    ]
    return "\n".join(lines)

def _memory_copy(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    src = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    src_len = len(case.inputs.vectors[0])
    dst_len = _buffer_length(case)
    count = case.inputs.scalars[0]
    lines = [
        f"int {case.function_name}() {{",
        f"  using Vec = tsl::simd<{case.base_spelling}, tsl::generic<{case.lanes}>>;",
        f"  static const {case.base_spelling} src_in[{src_len}] = {{{src}}};",
        f"  {case.base_spelling} src[{src_len + memory.source_offset}] = {{0}};",
        f"  {case.base_spelling} dst[{dst_len}] = {{0}};",
        f"  for (std::size_t i = 0; i < {src_len}; ++i) src[{memory.source_offset} + i] = src_in[i];",
        f"  tsl::{case.call_name}<Vec>(dst + {memory.buffer_offset}, src + {memory.source_offset}, "
        f"static_cast<{case.base_spelling}>({count}), static_cast<{case.base_spelling}>(0));",
        f"  static const {case.base_spelling} expected[{dst_len}] = {{{expected}}};",
        f'  return tsl::test::check_lanes<{case.base_spelling}>('
        f'"{case.case_name}", dst, expected, {dst_len});',
        "}",
    ]
    return "\n".join(lines)

def _pointer_lifetime(case: ValueTestCasePlan) -> str:
    args = ", ".join(f"static_cast<std::size_t>({value})" for value in case.inputs.scalars)
    alignment = case.inputs.scalars[1] if len(case.inputs.scalars) > 1 else None
    expect_nonnull = token_truthy(case.expectation.values[0])
    lines = [
        f"int {case.function_name}() {{",
        f"  void* ptr = tsl::{case.call_name}({args});",
        "  int failures = 0;",
    ]
    if expect_nonnull:
        lines.append(
            f'  if (ptr == nullptr) {{ std::fprintf(stderr, "FAIL {case.case_name}: null pointer\\n"); ++failures; }}'
        )
    else:
        lines.append(
            f'  if (ptr != nullptr) {{ std::fprintf(stderr, "FAIL {case.case_name}: expected null pointer\\n"); ++failures; }}'
        )
    if alignment is not None and expect_nonnull:
        lines.append(
            f"  if (ptr != nullptr && (reinterpret_cast<std::uintptr_t>(ptr) % "
            f"static_cast<std::size_t>({alignment})) != 0) {{ ++failures; }}"
        )
    lines.append("  if (ptr != nullptr) ::tsl::detail::mem_free(ptr);")
    lines.append("  return failures;")
    lines.append("}")
    return "\n".join(lines)

def _pointer_free(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    count = case.inputs.scalars[0]
    alignment = memory.alignment
    alloc = (
        f"::tsl::detail::mem_alloc_aligned(static_cast<std::size_t>({alignment}), "
        f"static_cast<std::size_t>({count}))"
        if alignment is not None
        else f"::tsl::detail::mem_alloc(static_cast<std::size_t>({count}))"
    )
    lines = [
        f"int {case.function_name}() {{",
        f"  void* ptr = {alloc};",
        f'  if (ptr == nullptr) {{ std::fprintf(stderr, "FAIL {case.case_name}: setup allocation failed\\n"); return 1; }}',
        f"  tsl::{case.call_name}(ptr);",
        "  return 0;",
        "}",
    ]
    return "\n".join(lines)


def _indexed_load(case: ValueTestCasePlan) -> str:
    index = case.index
    target = case.target
    assert target is not None and target.lanes is not None
    assert index is not None and index.lanes is not None and index.style is not None
    assert case.invocation.immediate is not None
    data = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    index_type = index.type_tag if index.type_tag is not None else case.type_tag
    index_base = (
        index.base_spelling if index.base_spelling is not None else case.base_spelling
    )
    indices = cpp_literal_list(case.inputs.vectors[1], index_type)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    lanes = target.lanes
    index_lanes = index.lanes
    scale = case.invocation.immediate
    pointer_indices = index.style == "pointer"
    lines = [
        f"int {case.function_name}() {{",
        *_hardware_length_guard(case),
        f"  using Vec = {_vector_type(case, case.base_spelling, lanes)};",
        f"  using Indices = {_vector_type(case, index_base, index_lanes)};",
        f"  static const {case.base_spelling} data_in[{len(case.inputs.vectors[0])}] = {{{data}}};",
        f"  static const {index_base} idx_in[{index_lanes}] = {{{indices}}};",
        f"  {case.base_spelling} data[{len(case.inputs.vectors[0])}] = {{0}};",
        f"  for (std::size_t i = 0; i < {len(case.inputs.vectors[0])}; ++i) data[i] = data_in[i];",
    ]
    if not pointer_indices:
        lines.extend(_register(case, "Indices", "idx", "idx_in", index_lanes))
    if case.inputs.masks:
        source = cpp_literal_list(case.inputs.vectors[2], case.type_tag)
        lines.append(_control_mask(case))
        lines.append(f"  static const {case.base_spelling} source_in[{lanes}] = {{{source}}};")
        lines.extend(_register(case, "Vec", "source", "source_in", lanes))
        args = "mask, data, idx, source"
    elif pointer_indices:
        args = "data, idx_in"
    else:
        args = "data, idx"
    lines.extend(
        [
            _vector_result(case, f"tsl::{case.call_name}<Vec, Indices, {scale}>({args})"),
            f"  static const {case.base_spelling} expected[{lanes}] = {{{expected}}};",
            f'  return tsl::test::check_lanes<{case.base_spelling}>('
            f'"{case.case_name}", result, expected, {lanes});',
            "}",
        ]
    )
    return "\n".join(lines)

def _indexed_store(case: ValueTestCasePlan) -> str:
    index = case.index
    assert index is not None and index.lanes is not None
    assert case.invocation.immediate is not None
    values = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    index_type = index.type_tag if index.type_tag is not None else case.type_tag
    index_base = (
        index.base_spelling if index.base_spelling is not None else case.base_spelling
    )
    indices = cpp_literal_list(case.inputs.vectors[1], index_type)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    lanes = case.lanes
    index_lanes = index.lanes
    scale = case.invocation.immediate
    buflen = _buffer_length(case)
    lines = [
        f"int {case.function_name}() {{",
        *_hardware_length_guard(case),
        f"  using Vec = {_vector_type(case, case.base_spelling, lanes)};",
        f"  using Indices = {_vector_type(case, index_base, index_lanes)};",
        f"  static const {case.base_spelling} value_in[{lanes}] = {{{values}}};",
        f"  static const {index_base} idx_in[{index_lanes}] = {{{indices}}};",
        f"  {case.base_spelling} data[{buflen}] = {{0}};",
        *_register(case, "Vec", "values", "value_in", lanes),
        *_register(case, "Indices", "idx", "idx_in", index_lanes),
    ]
    if case.inputs.masks:
        lines.append(_control_mask(case))
        lines.append(f"  tsl::{case.call_name}<Vec, Indices, {scale}>(mask, data, idx, values);")
    else:
        lines.append(f"  tsl::{case.call_name}<Vec, Indices, {scale}>(data, idx, values);")
    lines.extend(
        [
            f"  static const {case.base_spelling} expected[{buflen}] = {{{expected}}};",
            f'  return tsl::test::check_lanes<{case.base_spelling}>('
            f'"{case.case_name}", data, expected, {buflen});',
            "}",
        ]
    )
    return "\n".join(lines)


def _scalable_index_setup(
    lines: list[str], case: ValueTestCasePlan
) -> tuple[str, str]:
    index = case.index
    scalable = case.scalable
    assert index is not None and index.base_spelling is not None
    assert index.type_tag is not None and index.lanes is not None
    assert scalable is not None and scalable.load_name is not None
    authored = cpp_literal_list(case.inputs.vectors[1], index.type_tag)
    lines.extend(
        [
            f"  using Indices = tsl::simd<{index.base_spelling}, "
            f"tsl::{scalable.source_extension}>;",
            "  const std::size_t index_lanes = "
            + ("lanes;" if index.style == "pointer" else "Indices::lane_count();"),
            f"  static const {index.base_spelling} authored_indices[{index.lanes}] = "
            f"{{{authored}}};",
            f"  std::vector<{index.base_spelling}> index_values(index_lanes);",
            "  for (std::size_t i = 0; i < index_lanes; ++i) "
            f"index_values[i] = authored_indices[{_runtime_tile_index('i', index.lanes)}];",
        ]
    )
    if index.style == "pointer":
        return "Indices", "index_values.data()"
    lines.append(
        f"  typename Indices::register_type indices = "
        f"tsl::{scalable.load_name}<Indices, false>(index_values.data());"
    )
    return "Indices", "indices"


def _scalable_indexed_load(case: ValueTestCasePlan) -> str:
    scalable = case.scalable
    memory = _memory(case)
    index = case.index
    assert scalable is not None and scalable.store_name is not None
    assert index is not None and index.lanes is not None
    assert case.invocation.immediate is not None
    source_values = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    expected_values = cpp_literal_list(case.expectation.values, case.type_tag)
    lines = _scalable_header(case)
    lines.extend(
        [
            f"  static const {case.base_spelling} authored_memory[{_buffer_length(case)}] = "
            f"{{{source_values}}};",
            f"  std::vector<{case.base_spelling}> memory(authored_memory, "
            f"authored_memory + {_buffer_length(case)});",
        ]
    )
    _indices_type, indices = _scalable_index_setup(lines, case)
    args: list[str] = []
    if case.inputs.masks:
        lines.append(
            f"  typename Vec::mask_type mask = {_scalable_mask_from_bits(case, 0)};"
        )
        args.append("mask")
    args.extend(("memory.data()", indices))
    if len(case.inputs.vectors) == 3:
        args.append(_append_runtime_vector_input(lines, case, 2))
    lines.extend(
        [
            f"  typename Vec::register_type result = "
            f"tsl::{case.call_name}<Vec, Indices, {case.invocation.immediate}>("
            f"{', '.join(args)});",
            f"  static const {case.base_spelling} authored_expected[{case.lanes}] = "
            f"{{{expected_values}}};",
            f"  std::vector<{case.base_spelling}> expected(lanes);",
        ]
    )
    if case.expectation.scalable_layout == "indexed_partial":
        lines.extend(
            [
                "  for (std::size_t i = 0; i < lanes; ++i) expected[i] = 0;",
                "  for (std::size_t i = 0; i < index_lanes && i < lanes; ++i) "
                f"expected[i] = authored_expected["
                f"{_runtime_tile_index('i', index.lanes)}];",
            ]
        )
    else:
        lines.append(
            "  for (std::size_t i = 0; i < lanes; ++i) "
            f"expected[i] = authored_expected[{_runtime_tile_index('i', case.lanes)}];"
        )
    lines.extend(
        [
            f"  std::vector<{case.base_spelling}> actual(lanes);",
            f"  tsl::{scalable.store_name}<Vec, false>(actual.data(), result);",
            f'  return tsl::test::check_lanes<{case.base_spelling}>('
            f'"{case.case_name}", actual.data(), expected.data(), lanes);',
            "}",
        ]
    )
    return "\n".join(lines)


def _scalable_indexed_store(case: ValueTestCasePlan) -> str:
    scalable = case.scalable
    assert scalable is not None
    assert case.invocation.immediate is not None
    values = _append_runtime_vector_input((lines := _scalable_header(case)), case, 0)
    _indices_type, indices = _scalable_index_setup(lines, case)
    lines.extend(
        [
            f"  std::vector<{case.base_spelling}> actual({_buffer_length(case)});",
            f"  std::vector<{case.base_spelling}> expected({_buffer_length(case)});",
        ]
    )
    args: list[str] = []
    active = "true"
    if case.inputs.masks:
        lines.append(
            f"  typename Vec::mask_type mask = {_scalable_mask_from_bits(case, 0)};"
        )
        args.append("mask")
        assert scalable.mask_bits
        active = (
            f"(({scalable.mask_bits[0]}ull >> "
            f"({_runtime_tile_index('i', case.lanes)})) & 1u) != 0"
        )
    lines.extend(
        [
            "  for (std::size_t i = 0; i < lanes; ++i) {",
            f"    if ({active}) {{",
            "      auto* destination = reinterpret_cast<"
            f"{case.base_spelling}*>(reinterpret_cast<unsigned char*>(expected.data()) + "
            f"static_cast<std::ptrdiff_t>(index_values[i]) * {case.invocation.immediate});",
            "      *destination = in0[i];",
            "    }",
            "  }",
        ]
    )
    args.extend(("actual.data()", indices, values))
    lines.extend(
        [
            f"  tsl::{case.call_name}<Vec, Indices, {case.invocation.immediate}>("
            f"{', '.join(args)});",
            f'  return tsl::test::check_lanes<{case.base_spelling}>('
            f'"{case.case_name}", actual.data(), expected.data(), {_buffer_length(case)});',
            "}",
        ]
    )
    return "\n".join(lines)


def _scalable_indexed_checked(case: ValueTestCasePlan) -> str:
    checked = case.checked_precondition
    scalable = case.scalable
    index = case.index
    assert checked is not None and scalable is not None and index is not None
    assert index.base_spelling is not None and index.type_tag is not None
    assert index.lanes is not None and case.invocation.immediate is not None
    lines = _scalable_header(case)
    lines.extend(
        [
            f"  using Indices = tsl::simd<{index.base_spelling}, "
            f"tsl::{scalable.source_extension}>;",
            "  const std::size_t index_lanes = "
            + ("lanes;" if index.style == "pointer" else "Indices::lane_count();"),
            f"  std::vector<{index.base_spelling}> index_values(index_lanes);",
        ]
    )
    if checked.invalid_value is ValueTestInvalidPreconditionValue.INDEXED_ADDRESS_OUT_OF_RANGE:
        invalid_index = str(_buffer_length(case))
    elif checked.invalid_value is ValueTestInvalidPreconditionValue.INDEXED_ADDRESS_MISALIGNED:
        invalid_index = "1"
    else:
        raise ValueError("unsupported scalable indexed-memory checked value")
    invalid_lane = checked.invalid_lane_index
    assert invalid_lane is not None
    lines.append(
        f"  index_values[{invalid_lane}] = "
        f"static_cast<{index.base_spelling}>({invalid_index});"
    )
    indices = "index_values.data()"
    if index.style != "pointer":
        assert scalable.load_name is not None
        lines.append(
            f"  typename Indices::register_type indices = "
            f"tsl::{scalable.load_name}<Indices, false>(index_values.data());"
        )
        indices = "indices"
    args: list[str] = []
    if case.inputs.masks:
        lines.append(
            f"  typename Vec::mask_type mask = {_scalable_mask_from_bits(case, 0)};"
        )
        args.append("mask")
    result_kind = case.invocation.result_kind
    if result_kind == "v":
        source = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
        lines.extend(
            [
                f"  static const {case.base_spelling} authored_memory[{_buffer_length(case)}] = "
                f"{{{source}}};",
                f"  std::vector<{case.base_spelling}> memory(authored_memory, "
                f"authored_memory + {_buffer_length(case)});",
            ]
        )
        args.extend((
            f"tsl::span<{case.base_spelling} const>{{memory.data(), memory.size()}}",
            indices,
        ))
        if len(case.inputs.vectors) == 3:
            args.append(_append_runtime_vector_input(lines, case, 2))
        lines.extend(
            [
                "  tsl::precondition_error error = tsl::precondition_error::none;",
                f"  auto result = tsl::{case.call_name}_checked<"
                f"Vec, Indices, {case.invocation.immediate}>("
                f"{', '.join((*args, 'error'))});",
                "  (void)result;",
            ]
        )
        observed = "error"
    else:
        values = _append_runtime_vector_input(lines, case, 0)
        lines.extend(
            [
                f"  std::vector<{case.base_spelling}> memory({_buffer_length(case)});",
            ]
        )
        args.extend((
            f"tsl::span<{case.base_spelling}>{{memory.data(), memory.size()}}",
            indices,
            values,
        ))
        lines.append(
            f"  auto error = tsl::{case.call_name}_checked<"
            f"Vec, Indices, {case.invocation.immediate}>("
            f"{', '.join(args)});"
        )
        observed = "error"
    expected_error = {
        PreconditionErrorKind.INDEX_OUT_OF_BOUNDS: (
            "tsl::precondition_error::index_out_of_bounds"
        ),
        PreconditionErrorKind.MISALIGNED: "tsl::precondition_error::misaligned",
    }[checked.error]
    lines.append(f"  if ({observed} != {expected_error}) return 1;")
    if result_kind == "void":
        lines.extend(
            [
                "  for (auto value : memory) if (value != 0) return 1;",
            ]
        )
    lines.extend(("  return 0;", "}"))
    return "\n".join(lines)

def _stream(case: ValueTestCasePlan) -> str:
    literals = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    modifier = case.inputs.scalars[0]
    assert case.expectation.text is not None
    expected = _cpp_string_literal(case.expectation.text)
    lines = [
        f"int {case.function_name}() {{",
        f"  using Vec = tsl::simd<{case.base_spelling}, tsl::generic<{case.lanes}>>;",
        f"  static const {case.base_spelling} in0[{case.lanes}] = {{{literals}}};",
        "  typename Vec::register_type v;",
        f"  for (std::size_t i = 0; i < {case.lanes}; ++i) v[i] = in0[i];",
        "  std::string out;",
        f"  std::string result = tsl::{case.call_name}<Vec>(out, v, static_cast<{case.base_spelling}>({modifier}));",
        f"  if (result == {expected}) return 0;",
        f'  std::fprintf(stderr, "FAIL {case.case_name}: stream output mismatch\\n");',
        "  return 1;",
        "}",
    ]
    return "\n".join(lines)

def _load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    axis = _axis_suffix(case)
    lines = [
        f"int {case.function_name}() {{",
        *_hardware_length_guard(case),
        f"  using Vec = {_vector_type(case, case.base_spelling, case.lanes)};",
        f"  static const {case.base_spelling} data[{case.lanes}] = {{{literals}}};",
        f"  {_memory_alignment(case)}{case.base_spelling} "
        f"buf[{memory.buffer_offset + case.lanes}] = {{0}};",
        f"  for (std::size_t i = 0; i < {case.lanes}; ++i) "
        f"buf[{memory.buffer_offset} + i] = data[i];",
        _vector_result(
            case, f"tsl::{case.call_name}<Vec{axis}>(buf + {memory.buffer_offset})"
        ),
        f"  static const {case.base_spelling} expected[{case.lanes}] = {{{expected}}};",
        f'  return tsl::test::check_lanes<{case.base_spelling}>('
        f'"{case.case_name}", result, expected, {case.lanes});',
        "}",
    ]
    return "\n".join(lines)

def _store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    literals = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    expected = cpp_literal_list(case.expectation.values, case.type_tag)
    axis = _axis_suffix(case)
    buflen = _buffer_length(case)
    lines = [
        f"int {case.function_name}() {{",
        f"  using Vec = tsl::simd<{case.base_spelling}, tsl::generic<{case.lanes}>>;",
        f"  static const {case.base_spelling} in0[{case.lanes}] = {{{literals}}};",
        "  typename Vec::register_type v;",
        f"  for (std::size_t i = 0; i < {case.lanes}; ++i) v[i] = in0[i];",
        f"  {case.base_spelling} buf[{buflen}] = {{0}};",
        f"  tsl::{case.call_name}<Vec{axis}>(buf + {memory.buffer_offset}, v);",
        f"  static const {case.base_spelling} expected[{buflen}] = {{{expected}}};",
        f'  return tsl::test::check_lanes<{case.base_spelling}>('
        f'"{case.case_name}", buf, expected, {buflen});',
        "}",
    ]
    return "\n".join(lines)

def _scalable_masked_pointer_load(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    scalable = case.scalable
    if scalable is None or not scalable.mask_bits or not scalable.value_harness_ready:
        raise ValueError(
            "scalable masked-load C++ value test requires extension, mask input, "
            "and load/store harness primitives"
        )
    authored_memory = cpp_literal_list(case.inputs.vectors[0], case.type_tag)
    authored_expected = cpp_literal_list(case.expectation.values, case.type_tag)
    axis = _axis_suffix(case)
    lines = _scalable_header(case)
    lines.extend(
        [
            f"  static const {case.base_spelling} authored_memory[{case.lanes}] = "
            f"{{{authored_memory}}};",
            f"  std::vector<{case.base_spelling}> memory({memory.buffer_offset} + lanes);",
            f"  for (std::size_t i = 0; i < lanes; ++i) "
            f"memory[{memory.buffer_offset} + i] = "
            f"authored_memory[{_runtime_tile_index('i', case.lanes)}];",
            f"  typename Vec::mask_type mask = {_scalable_mask_from_bits(case, 0)};",
        ]
    )
    call_args = f"mask, memory.data() + {memory.buffer_offset}"
    if len(case.inputs.vectors) == 2:
        pass_through = _append_runtime_vector_input(lines, case, 1)
        call_args += f", {pass_through}"
    lines.extend(
        [
            f"  typename Vec::register_type result = "
            f"tsl::{case.call_name}<Vec{axis}>({call_args});",
            f"  std::vector<{case.base_spelling}> actual(lanes);",
            f"  tsl::{scalable.store_name}<Vec, false>(actual.data(), result);",
            f"  static const {case.base_spelling} authored_expected[{case.lanes}] = "
            f"{{{authored_expected}}};",
            f"  std::vector<{case.base_spelling}> expected(lanes);",
            f"  for (std::size_t i = 0; i < lanes; ++i) expected[i] = "
            f"authored_expected[{_runtime_tile_index('i', case.lanes)}];",
            f'  return tsl::test::check_lanes<{case.base_spelling}>('
            f'"{case.case_name}", actual.data(), expected.data(), lanes);',
            "}",
        ]
    )
    return "\n".join(lines)


def _scalable_masked_pointer_store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    scalable = case.scalable
    if scalable is None or not scalable.mask_bits or not scalable.value_harness_ready:
        raise ValueError(
            "scalable masked-store C++ value test requires extension, mask input, "
            "and load/store harness primitives"
        )
    authored_expected = cpp_literal_list(case.expectation.values, case.type_tag)
    axis = _axis_suffix(case)
    lines = _scalable_header(case)
    value = _append_runtime_vector_input(lines, case, 0)
    lines.extend(
        [
            f"  typename Vec::mask_type mask = {_scalable_mask_from_bits(case, 0)};",
            f"  std::vector<{case.base_spelling}> actual({memory.buffer_offset} + lanes);",
            f"  static const {case.base_spelling} authored_expected[{case.lanes}] = "
            f"{{{authored_expected}}};",
            f"  std::vector<{case.base_spelling}> expected({memory.buffer_offset} + lanes);",
            f"  for (std::size_t i = 0; i < lanes; ++i) "
            f"expected[{memory.buffer_offset} + i] = "
            f"authored_expected[{_runtime_tile_index('i', case.lanes)}];",
            f"  tsl::{case.call_name}<Vec{axis}>("
            f"mask, actual.data() + {memory.buffer_offset}, {value});",
            f'  return tsl::test::check_lanes<{case.base_spelling}>('
            f'"{case.case_name}", actual.data(), expected.data(), expected.size());',
            "}",
        ]
    )
    return "\n".join(lines)


def _scalable_mask_store(case: ValueTestCasePlan) -> str:
    memory = _memory(case)
    scalable = case.scalable
    target = case.target
    if scalable is None or not scalable.mask_bits or target is None:
        raise ValueError(
            "scalable mask-store C++ value test requires extension, lanes, "
            "mask input, and storage layout"
        )
    storage_type = target.base_spelling
    expected_type = target.type_tag
    assert storage_type is not None and expected_type is not None
    expected = cpp_literal_list(case.expectation.values, expected_type)
    authored_len = len(case.expectation.values)
    axis = _axis_suffix(case)
    lines = _scalable_header(case)
    lines.extend(
        [
            f"  typename Vec::mask_type mask = {_scalable_mask_from_bits(case, 0)};",
            f"  static const {storage_type} authored_expected[{authored_len}] = {{{expected}}};",
            f"  std::vector<{storage_type}> actual({memory.buffer_offset} + lanes);",
            f"  std::vector<{storage_type}> expected({memory.buffer_offset} + lanes);",
            f"  for (std::size_t i = 0; i < {memory.buffer_offset}; ++i) "
            "expected[i] = authored_expected[i];",
            f"  for (std::size_t i = 0; i < lanes; ++i) expected[{memory.buffer_offset} + i] = "
            f"authored_expected[{memory.buffer_offset} + ({_runtime_tile_index('i', case.lanes)})];",
            f"  tsl::{case.call_name}<Vec{axis}>("
            "reinterpret_cast<typename Vec::base_type *>(actual.data() + "
            f"{memory.buffer_offset}), mask);",
            f'  return tsl::test::check_lanes<{storage_type}>('
            f'"{case.case_name}", actual.data(), expected.data(), expected.size());',
            "}",
        ]
    )
    return "\n".join(lines)



def _scalable_lane_bytes(case: ValueTestCasePlan) -> list[str]:
    """Bytes with the authored mask repeated over all lanes, between two guard bytes."""

    scalable = case.scalable
    assert scalable is not None and len(scalable.mask_bits) == 1
    lane = _runtime_tile_index("i", case.lanes)
    return [
        "  const std::size_t bytes = (lanes + 7) / 8;",
        "  std::vector<std::uint8_t> expected(bytes + 2, 0);",
        "  expected.front() = expected.back() = 0xA5;",
        "  for (std::size_t i = 0; i < lanes; ++i) {",
        f"    if (({scalable.mask_bits[0]}ull >> ({lane})) & 1) "
        "expected[1 + i / 8] |= static_cast<std::uint8_t>(1u << (i % 8));",
        "  }",
    ]


def _scalable_lane_bits_load(case: ValueTestCasePlan) -> str:
    lines = _scalable_header(case)
    lines.extend(
        [
            *_scalable_lane_bytes(case),
            "  // The bits after the last lane must not matter.",
            "  if (lanes < 8) expected[1] |= static_cast<std::uint8_t>(0xFFu << lanes);",
            f"  typename Vec::mask_type result = tsl::{case.call_name}<Vec>(expected.data() + 1);",
            f"  return {_scalable_mask_check(case)};",
            "}",
        ]
    )
    return "\n".join(lines)


def _scalable_lane_bits_store(case: ValueTestCasePlan) -> str:
    lines = _scalable_header(case)
    lines.extend(
        [
            *_scalable_lane_bytes(case),
            f"  typename Vec::mask_type mask = {_scalable_mask_from_bits(case, 0)};",
            "  std::vector<std::uint8_t> actual(bytes + 2, 0xA5);",
            f"  tsl::{case.call_name}<Vec>(actual.data() + 1, mask);",
            "  int failures = tsl::test::check_lanes<std::uint8_t>("
            f'"{case.case_name}", actual.data(), expected.data(), expected.size());',
            f'  failures += tsl::test::check_lane_bits("{case.case_name}", '
            f"{_LANE_BITS_OF_MASK}, actual.data() + 1, lanes);",
            "  return failures;",
            "}",
        ]
    )
    return "\n".join(lines)


__all__ = (
    "_scalable_lane_bits_load",
    "_scalable_lane_bits_store",
    "_scalar_pointer_load",
    "_scalar_pointer_store",
    "_mask_pointer_load",
    "_mask_store",
    "_scalable_mask_store",
    "_scalable_masked_pointer_load",
    "_scalable_masked_pointer_store",
    "_masked_pointer_load",
    "_masked_pointer_store",
    "_memory_copy",
    "_pointer_lifetime",
    "_pointer_free",
    "_indexed_load",
    "_indexed_store",
    "_scalable_indexed_load",
    "_scalable_indexed_store",
    "_scalable_indexed_checked",
    "_stream",
    "_load",
    "_store",
)

"""Native loads and mask memory run with a different value in every lane."""

from __future__ import annotations

from pathlib import Path

import pytest

from cpp_value_sources import cpp_value_tests
from tslc.api import generate_project
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.lower.lowerer import LoweredSpecialization
from tslc.pipeline import GenerationResult
from tslc.value_tests.model import ValueTestCasePlan
from tslc.value_tests.planner import _missing_differential_helpers

_LOADS = ("load", "load_maskz", "load_mask", "expand_load")
_LANE_BITS = ("load_lane_bits", "store_lane_bits")
_LANE_WORDS = ("load_mask_repr", "store_mask_repr")
_EXTENSIONS = ("sse", "avx2", "avx512")


@pytest.fixture(scope="module")
def generated(data_root: Path, machine_profiles_path: Path) -> GenerationResult:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=["load", "expand_load", *_LANE_BITS, *_LANE_WORDS],
        profiles=["skylake"],
        type_tags=["si8", "f32"],
        backends=["cpp", "rust"],
        test_harness=True,
    )
    assert not [item for item in result.diagnostics if item.severity == "error"]
    return result


def _hardware_cases(
    result: GenerationResult, backend: str, names: tuple[str, ...]
) -> list[ValueTestCasePlan]:
    assert result.rendered is not None
    return [
        case
        for profile in result.rendered.value_tests.profiles_for(backend)
        for case in profile.cases
        if case.call_name in names
        and case.differential is not None
        and case.differential.fuzz_seed is None
    ]


def _active(case: ValueTestCasePlan, bits: str) -> list[bool]:
    return [bool(int(bits) >> lane & 1) for lane in range(case.lanes)]


@pytest.mark.parametrize("backend", ("cpp", "rust"))
def test_loads_compute_their_lanes_from_the_operands(
    generated: GenerationResult, backend: str
) -> None:
    cases = _hardware_cases(generated, backend, _LOADS)

    assert cases
    for case in cases:
        memory = case.inputs.vectors[0]
        assert len(set(memory)) == case.lanes, case.function_name
        active = (
            _active(case, case.inputs.masks[0]) if case.inputs.masks else [True] * case.lanes
        )
        zero = "0.0" if case.type_tag.startswith("f") else "0"
        inactive = (
            case.inputs.vectors[1] if case.call_name == "load_mask" else (zero,) * case.lanes
        )
        assert all(a != b for a, b in zip(inactive, memory)), case.function_name
        compact = iter(memory)
        expected = tuple(
            (next(compact) if case.call_name == "expand_load" else memory[lane])
            if used
            else inactive[lane]
            for lane, used in enumerate(active)
        )
        assert case.expectation.values == expected, case.function_name


@pytest.mark.parametrize("backend", ("cpp", "rust"))
def test_mask_memory_holds_lane_bits_in_bytes(
    generated: GenerationResult, backend: str
) -> None:
    cases = _hardware_cases(generated, backend, _LANE_BITS)

    assert {(case.call_name, case.lanes) for case in cases} >= {
        ("load_lane_bits", 4),
        ("store_lane_bits", 4),
        ("load_lane_bits", 64),
        ("store_lane_bits", 64),
    }
    for case in cases:
        assert case.memory is not None and case.target is None
        assert case.memory.storage == "lane_bits" and case.memory.buffer_offset == 1
        loads = case.call_name == "load_lane_bits"
        mask = int(case.expectation.values[0] if loads else case.inputs.masks[0])
        buffer = case.inputs.vectors[0] if loads else case.expectation.values
        first, *memory, last = (int(byte) for byte in buffer)
        assert first == last == 0 and len(memory) == (case.lanes + 7) // 8
        stored = int.from_bytes(bytes(memory), "little")
        assert stored & ((1 << case.lanes) - 1) == mask, case.function_name
        # A load gets set bits after the last lane, and a store must clear them.
        padding = stored >> case.lanes
        assert padding == ((1 << 8 * len(memory) - case.lanes) - 1 if loads else 0)


@pytest.mark.parametrize("backend", ("cpp", "rust"))
def test_mask_memory_holds_one_word_per_lane(
    generated: GenerationResult, backend: str
) -> None:
    cases = _hardware_cases(generated, backend, _LANE_WORDS)

    assert cases
    for case in cases:
        assert case.memory is not None and case.target is not None
        loads = case.call_name == "load_mask_repr"
        mask = case.expectation.values[0] if loads else case.inputs.masks[0]
        buffer = case.inputs.vectors[0] if loads else case.expectation.values
        words = [int(word) for word in buffer[case.memory.buffer_offset :]]
        assert not any(int(word) for word in buffer[: case.memory.buffer_offset])
        assert case.memory.storage == "lane_words"
        assert case.target.type_tag is not None
        word_bits = SCALAR_TYPE_INFOS[case.target.type_tag].bit_width
        assert word_bits == SCALAR_TYPE_INFOS[case.type_tag].bit_width
        active = _active(case, mask)
        assert [bool(word) for word in words[: case.lanes]] == active, case.function_name
        if loads:
            assert all(word.bit_count() <= 1 for word in words)
        else:
            assert set(words[: case.lanes]) == {0, (1 << word_bits) - 1}
            assert not any(words[case.lanes :]) and len(words) == 2 * case.lanes


@pytest.mark.parametrize("backend", ("cpp", "rust"))
def test_every_hardware_type_runs_every_attribute_value_with_opposite_masks(
    generated: GenerationResult, backend: str
) -> None:
    masks: dict[tuple[str, str, str, tuple[str, ...]], list[int]] = {}
    offsets: dict[str, set[int]] = {"true": set(), "false": set()}
    for case in _hardware_cases(generated, backend, (*_LOADS, *_LANE_WORDS)):
        assert case.differential is not None and case.memory is not None
        axis = case.invocation.axis_args
        offsets[axis[0]].add(case.memory.buffer_offset)
        if case.call_name == "load":
            continue
        key = (case.differential.hardware_extension, case.call_name, case.type_tag, axis)
        bits = case.inputs.masks or case.expectation.values
        masks.setdefault(key, []).append(int(bits[0]))
        if len(masks[key]) == 2:
            assert masks[key][0] ^ masks[key][1] == (1 << case.lanes) - 1, key

    assert offsets["true"] == {0} and 0 not in offsets["false"]
    assert all(len(pair) == 2 for pair in masks.values())
    for extension in _EXTENSIONS:
        for aligned in ("true", "false"):
            for name in ("load_maskz", "load_mask"):
                assert (extension, name, "si8", (aligned,)) in masks
            for name in _LANE_WORDS:
                for type_tag in ("si8", "f32"):
                    assert (extension, name, type_tag, (aligned,)) in masks
        assert (extension, "expand_load", "f32", ("true",)) in masks


def test_hardware_loads_use_native_types_and_aligned_memory(
    generated: GenerationResult,
) -> None:
    content = {
        artifact.logical_path: artifact.content for artifact in generated.artifacts.artifacts
    }
    cpp = cpp_value_tests(content, "skylake")
    start = cpp.index("int test_diff_avx512_load_mask_f32_aligned_true()")
    body = cpp[start : cpp.index("\n}\n", start)]
    assert "using Vec = tsl::simd<float, tsl::avx512>;" in body
    assert "alignas(64) float buf[16]" in body
    assert "tsl::to_array<Vec>(tsl::load_mask<Vec, true>(mask, buf + 0, v1))" in body
    start = cpp.index("int test_diff_avx2_store_lane_bits_si8()")
    body = cpp[start : cpp.index("\n}\n", start)]
    # One byte behind an aligned address is not aligned for the 32-bit integral mask.
    assert "alignas(64) std::uint8_t buf[6]" in body
    assert "tsl::store_lane_bits<Vec>(buf + 1, mask);" in body
    assert "tsl::to_mask<Vec>(static_cast<typename Vec::imask_type>(" in body

    rust = content["rust/tests/values.rs"]
    start = rust.index("fn test_diff_sse_load_mask_repr_f32_aligned_true()")
    body = rust[start : rust.index("\n    }\n", start)]
    assert "type Vec = Simd<f32, Sse>;" in body
    assert "#[repr(C, align(64))]" in body
    assert "to_integral::<Vec>(result)" in body
    # `Self` is not in scope inside a target-feature function.
    library = content["rust/src/tsl_skylake.rs"]
    assert "load_unaligned::<<Simd<i8, Sse> as SimdVector>::ImaskType>(bytes)" in library
    assert "load_unaligned::<Self" not in library


def test_mask_memory_type_needs_no_vector_helper(generated: GenerationResult) -> None:
    case = next(
        case
        for case in _hardware_cases(generated, "cpp", ("load_mask_repr",))
        if case.function_name == "test_diff_avx2_load_mask_repr_f32_aligned_true"
    )
    specializations = generated.emitted_profiles[0].specializations_by_backend["cpp"]
    only_float = {
        name: tuple(spec for spec in specs if spec.type_tag == "f32")
        for name, specs in specializations.items()
    }

    def missing(
        available: dict[str, tuple[LoweredSpecialization, ...]],
    ) -> tuple[str, ...]:
        return _missing_differential_helpers(case, available, compares_result=True)

    assert missing(only_float) == ()
    assert missing({**only_float, "to_integral": ()}) == ("to_integral",)


def test_mask_loads_do_not_convert_an_element_to_a_mask(generated: GenerationResult) -> None:
    specializations = generated.emitted_profiles[0].specializations_by_backend["cpp"]
    bits = {
        spec.extension_name: spec.body_text for spec in specializations["load_lane_bits"]
    }
    assert {"scalar", "generic", *_EXTENSIONS} <= set(bits)
    for name in _EXTENSIONS:
        assert "(*bytes)" not in bits[name] and "load_unaligned<" in bits[name]
    # A nonzero word may have its low bits clear.
    words = [
        spec.body_text
        for spec in specializations["load_mask_repr"]
        if spec.extension_name == "scalar"
    ]
    assert words and all("!= static_cast<" in body for body in words)

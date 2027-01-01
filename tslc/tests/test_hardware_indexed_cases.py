"""Native gather and scatter bodies run with a different address in every lane."""

from __future__ import annotations

from pathlib import Path

import pytest

from cpp_value_sources import cpp_value_tests
from tslc.api import generate_project
from tslc.catalog.scalar_types import SCALAR_TYPE_INFOS
from tslc.pipeline import GenerationResult
from tslc.value_tests.model import ValueTestCasePlan
from tslc.value_tests.planner import _missing_differential_helpers

_PRIMITIVES = ("gather", "gather_narrow", "gather_narrow_partial", "scatter")


@pytest.fixture(scope="module")
def generated(data_root: Path, machine_profiles_path: Path) -> GenerationResult:
    result = generate_project(
        [data_root],
        machine_profiles_path=machine_profiles_path,
        primitives=list(_PRIMITIVES),
        profiles=["skylake"],
        type_tags=["si8", "ui32", "f32", "si32", "si64", "ui64"],
        backends=["cpp", "rust"],
        test_harness=True,
    )
    assert not [item for item in result.diagnostics if item.severity == "error"]
    return result


def _hardware_cases(
    result: GenerationResult, backend: str, *, clang: bool = False
) -> list[ValueTestCasePlan]:
    assert result.rendered is not None
    return [
        case
        for profile in result.rendered.value_tests.profiles_for(backend)
        for case in profile.cases
        if case.kind in {"indexed_load", "indexed_store"}
        and case.differential is not None
        and (clang or case.header_group is None)
    ]


def _simulate(case: ValueTestCasePlan) -> tuple[tuple[str, ...], list[int]]:
    """Run the documented loop on byte addresses; return the result and used addresses."""

    assert case.index is not None and case.invocation.immediate is not None
    scale = int(case.invocation.immediate)
    size = SCALAR_TYPE_INFOS[case.type_tag].bit_width // 8
    addresses = [int(index) * scale for index in case.inputs.vectors[1]]
    assert len(addresses) == case.index.lanes
    active = [
        not case.inputs.masks or bool(int(case.inputs.masks[0]) >> lane & 1)
        for lane in range(len(addresses))
    ]
    zero = "0.0" if case.type_tag.startswith("f") else "0"
    if case.kind == "indexed_store":
        assert case.memory is not None and case.memory.buffer_length is not None
        stored = {offset * size: zero for offset in range(case.memory.buffer_length)}
        for address, value, used in zip(addresses, case.inputs.vectors[0], active):
            if used:
                assert address in stored
                stored[address] = value
        return tuple(stored.values()), addresses
    memory = {offset * size: value for offset, value in enumerate(case.inputs.vectors[0])}
    source = case.inputs.vectors[2] if case.inputs.masks else (zero,) * case.lanes
    loaded = [
        memory[address] if used else source[lane]
        for lane, (address, used) in enumerate(zip(addresses, active))
    ]
    return (*loaded, *source[len(loaded) :]), addresses


@pytest.mark.parametrize("backend", ("cpp", "rust"))
def test_expected_lanes_follow_from_the_operands(
    generated: GenerationResult, backend: str
) -> None:
    cases = _hardware_cases(generated, backend, clang=True)

    assert cases
    for case in cases:
        expected, addresses = _simulate(case)
        assert case.expectation.values == expected, case.function_name
        repeated = case.function_name.endswith("_repeated")
        assert (len(set(addresses)) == len(addresses)) is not repeated, case.function_name
        if case.inputs.masks and len(addresses) > 1:
            assert 0 < int(case.inputs.masks[0]) < (1 << len(addresses)) - 1


@pytest.mark.parametrize("backend", ("cpp", "rust"))
def test_every_hardware_width_runs_every_instruction_scale(
    generated: GenerationResult, backend: str
) -> None:
    scales: dict[tuple[str, str, str], set[int]] = {}
    for case in _hardware_cases(generated, backend):
        assert case.differential is not None and case.invocation.immediate is not None
        key = (case.differential.hardware_extension, case.call_name, case.type_tag)
        scales.setdefault(key, set()).add(int(case.invocation.immediate))

    for extension in ("sse", "avx2", "avx512"):
        for name in ("gather", "gather_mask", "scatter", "scatter_maskz"):
            assert scales[extension, name, "si8"] == {1}
            for type_tag in ("ui32", "si32", "f32"):
                assert scales[extension, name, type_tag] == {1, 2, 4, 8, 12}
            for type_tag in ("ui64", "si64"):
                assert scales[extension, name, type_tag] == {1, 2, 4, 8, 24}
        for name in ("gather_narrow", "gather_narrow_partial"):
            assert scales[extension, name, "f32"] == {1, 2, 4, 8, 12}


def test_hardware_cases_use_native_registers_and_masks(generated: GenerationResult) -> None:
    content = {
        artifact.logical_path: artifact.content for artifact in generated.artifacts.artifacts
    }
    cpp = cpp_value_tests(content, "skylake")
    start = cpp.index("int test_diff_avx512_gather_mask_si64_index_si64_scale_2()")
    body = cpp[start : cpp.index("\n}\n", start)]
    assert "using Vec = tsl::simd<int64_t, tsl::avx512>;" in body
    assert "using Indices = tsl::simd<int64_t, tsl::avx512>;" in body
    assert "tsl::from_array<Indices>(idx_lanes)" in body
    assert "tsl::to_mask<Vec>(static_cast<typename Vec::imask_type>(" in body
    assert "tsl::to_array<Vec>(tsl::gather_mask<Vec, Indices, 2>(mask, data, idx, source))" in body

    rust = content["rust/tests/values.rs"]
    start = rust.index("fn test_diff_avx2_scatter_ui32_index_ui32_scale_4_repeated()")
    body = rust[start : rust.index("\n    }\n", start)]
    assert "type Vec = Simd<u32, Avx2>;" in body
    assert "let idx = from_array::<Indices>(&idx_lanes);" in body
    assert "scatter::<Vec, Indices, 4, 8>(data.as_mut_ptr(), idx, values)" in body


def test_index_vector_needs_its_own_array_helper(generated: GenerationResult) -> None:
    case = next(
        case
        for case in _hardware_cases(generated, "cpp")
        if case.function_name == "test_diff_avx2_gather_f32_index_si32_scale_4"
    )

    specializations = generated.emitted_profiles[0].specializations_by_backend["cpp"]

    assert (
        _missing_differential_helpers(case, specializations, compares_result=True) == ()
    )
    without_index = {
        **specializations,
        "from_array": tuple(
            spec for spec in specializations["from_array"] if spec.type_tag != "si32"
        ),
    }
    missing = _missing_differential_helpers(case, without_index, compares_result=True)
    assert missing == ("from_array",)

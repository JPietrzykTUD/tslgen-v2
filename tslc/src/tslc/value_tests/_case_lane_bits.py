"""Cases for masks in memory as bytes with one bit per lane, lowest lane first."""

from __future__ import annotations

from tslc.catalog.model import Catalog, Primitive, TestCase
from tslc.lower.lowerer import LoweredSpecialization
from tslc.value_tests._case_common import ordinary_base_spelling
from tslc.value_tests._case_conversion import fixed_hardware_specs
from tslc.value_tests._case_hardware_common import (
    MAX_LANES,
    hardware_differential,
    hardware_invocation,
    mask_bits,
    opposite_lane_masks,
)
from tslc.value_tests._case_scalable_common import (
    scalable_case_facts,
    scalable_function_name,
)
from tslc.value_tests.case_helpers import (
    maskish_inputs,
    plan_case,
    sanitize,
    vector_inputs,
)
from tslc.value_tests.lane_math import whole_lanes
from tslc.value_tests.literals import mask_bits_value
from tslc.value_tests.model import (
    HarnessPrimitiveNames,
    ValueTestBackendSupport,
    ValueTestCasePlan,
    ValueTestExpectation,
    ValueTestInputs,
    ValueTestInvocation,
    ValueTestMemory,
)

# One byte in front of the mask, so that its address is not aligned.
_OFFSET = 1


def lane_bits_load_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
) -> ValueTestCasePlan | None:
    base_spelling = ordinary_base_spelling(case, specs)
    buffers = vector_inputs(case)
    offset = case.offset or 0
    if (
        base_spelling is None
        or case.lanes is None
        or len(buffers) != 1
        or len(buffers[0]) < offset + (case.lanes + 7) // 8
        or len(case.expected) != 1
    ):
        return None
    return plan_case(
        "mask_pointer_load",
        name,
        index,
        case,
        specs,
        base_spelling,
        vector_inputs=buffers,
        storage="lane_bits",
        buffer_offset=offset,
        buffer_length=len(buffers[0]),
        lanes=case.lanes,
    )


def lane_bits_store_case(
    name: str,
    index: int,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
) -> ValueTestCasePlan | None:
    base_spelling = ordinary_base_spelling(case, specs)
    masks = maskish_inputs(case)
    offset = case.offset or 0
    if (
        base_spelling is None
        or case.lanes is None
        or len(masks) != 1
        or len(case.expected) < offset + (case.lanes + 7) // 8
    ):
        return None
    return plan_case(
        "mask_store",
        name,
        index,
        case,
        specs,
        base_spelling,
        mask_inputs=masks,
        expected=case.expected,
        storage="lane_bits",
        buffer_offset=offset,
        buffer_length=len(case.expected),
        lanes=case.lanes,
    )


def hardware_lane_bits_cases(
    name: str,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    harness: HarnessPrimitiveNames,
    backend_id: str,
    primitive: Primitive,
) -> list[ValueTestCasePlan]:
    """Load or store two opposite masks per hardware type, between two other bytes."""

    del primitive
    if (
        harness.from_array is None
        or harness.to_array is None
        or harness.to_integral is None
        or harness.to_mask is None
    ):
        return []
    emitted: list[ValueTestCasePlan] = []
    for spec, extension in fixed_hardware_specs(specs, catalog):
        lanes = whole_lanes(extension.vector_bits, spec.type_tag)
        if lanes is None or lanes > MAX_LANES:
            continue
        loads = spec.result_kind == "m"
        for label, active in opposite_lane_masks(lanes):
            bits = mask_bits(active)
            memory = _lane_bytes(bits, lanes, clear_padding=not loads)
            buffer = tuple(str(byte) for byte in (0, *memory, 0))
            emitted.append(
                ValueTestCasePlan(
                    kind="mask_pointer_load" if loads else "mask_store",
                    function_name=(
                        f"test_diff_{spec.extension_name}_{sanitize(name)}"
                        f"_{spec.type_tag}{label}"
                    ),
                    case_name=f"{name}:{spec.extension_name}:{spec.type_tag}{label}",
                    call_name=name,
                    type_tag=spec.type_tag,
                    base_spelling=spec.base_type_spelling,
                    lanes=lanes,
                    inputs=(
                        ValueTestInputs(vectors=(buffer,))
                        if loads
                        else ValueTestInputs(masks=(str(bits),))
                    ),
                    expectation=ValueTestExpectation(
                        values=(str(bits),) if loads else buffer
                    ),
                    invocation=hardware_invocation(spec, specs),
                    memory=ValueTestMemory(
                        buffer_offset=_OFFSET,
                        buffer_length=len(buffer),
                        storage="lane_bits",
                    ),
                    differential=hardware_differential(
                        extension, harness, backend_id, masked=not loads
                    ),
                )
            )
    return emitted


def _lane_bytes(bits: int, lanes: int, *, clear_padding: bool) -> bytes:
    """The bytes of a mask. A load must ignore the bits after the last lane."""

    size = (lanes + 7) // 8
    padding = 0 if clear_padding else (1 << 8 * size) - (1 << lanes)
    return (bits | padding).to_bytes(size, "little")


def scalable_lane_bits_cases(
    name: str,
    case: TestCase,
    specs: tuple[LoweredSpecialization, ...],
    catalog: Catalog,
    backend: ValueTestBackendSupport,
) -> tuple[ValueTestCasePlan, ...]:
    """Repeat the authored mask over the lanes of each runtime-sized register."""

    if case.lanes is None or not case.expected:
        return ()
    loads = specs[0].result_kind == "m"
    masks = (case.expected[0],) if loads else maskish_inputs(case)
    if len(masks) != 1:
        return ()
    bits = mask_bits_value(masks[0])
    if bits is None:
        return ()
    plans: list[ValueTestCasePlan] = []
    for spec in specs:
        if spec.type_tag != case.type_tag or (
            case.extension is not None and spec.extension_name != case.extension
        ):
            continue
        scalable = scalable_case_facts(
            spec,
            catalog,
            backend,
            mask_bit_tokens=masks,
            expected_mask_bits=bits if loads else None,
        )
        if scalable is None:
            continue
        plans.append(
            ValueTestCasePlan(
                kind=(
                    "scalable_lane_bits_load" if loads else "scalable_lane_bits_store"
                ),
                function_name=scalable_function_name(
                    spec.extension_name, case.name, call_name=name
                ),
                case_name=case.name,
                call_name=name,
                type_tag=case.type_tag,
                base_spelling=spec.base_type_spelling,
                lanes=case.lanes,
                inputs=ValueTestInputs(masks=masks),
                expectation=ValueTestExpectation(values=masks),
                invocation=ValueTestInvocation(
                    result_kind=spec.result_kind, param_kinds=spec.param_kinds
                ),
                scalable=scalable,
            )
        )
    return tuple(plans)


__all__ = (
    "hardware_lane_bits_cases",
    "lane_bits_load_case",
    "lane_bits_store_case",
    "scalable_lane_bits_cases",
)
